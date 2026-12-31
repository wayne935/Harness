"""Command line entry point.

    harness run "Write a CLI that counts words in a file" --cwd ~/scratch/demo
    harness run "..." --who claude      # Claude alone; or antigravity, or team for both; default: auto
    harness run "..." --mock            # dry run: Claude plans and checks, but nobody does the work
    harness run "..." --cwd DIR --verify "python -m pytest -q"   # must exit 0 for the task to pass
    harness resume <task_id>            # carry on with a paused task (usage limit, Ctrl+C, ...)
    harness answer <task_id>            # answer the questions of a task started with --questions ask
    harness show <task_id>              # print the Propose/Probe/Compose tree
    harness list                        # recent tasks
    harness lessons [--all]             # the team's playbook (Level 2 learning)
    harness checks [list|add|retire|restore]  # lessons enforced automatically after every executor run
    harness practice run [--only a,b]   # step 4: a graded practice round
    harness practice report             # scorecard across rounds
    harness serve [--port 8765]         # local dashboard at http://127.0.0.1:8765
    harness mcp --home <Harness folder> # MCP server for Claude Desktop (see README)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

from . import briefing, sources, tryout
from .config import Settings, clean_path
from .executor import AgyBridgeExecutor, alone, cannot_run, executor_for
from .loop import CannotResume, Harness, claim, open_questions, pause, submit_answers
from .orchestrator import make_orchestrator
from .store import FolderBusy, Store


async def _run(args, settings: Settings) -> int:
    if bool(args.goal) == bool(args.goal_file):
        print("Give either a goal or --goal-file", file=sys.stderr)
        return 1
    if args.goal_file:
        with open(args.goal_file, encoding="utf-8-sig") as f:
            args.goal = f.read().strip()
    store = Store(settings.db_path)
    options = {k: v for k, v in (
        ("verify", args.verify), ("mock", args.mock), ("who", args.who if args.who != "team" else ""),
        ("questions", args.questions if args.questions != "off" else ""), ("auto_resume", args.auto_resume)) if v}
    if why := cannot_run(settings, options):
        print(why, file=sys.stderr)
        return 1
    executor = executor_for(settings, options)
    cwd = clean_path(args.cwd) if args.cwd else None
    if cwd and not os.path.isdir(cwd):
        print(f"Working directory does not exist: {cwd}", file=sys.stderr)
        return 1
    if args.verify and not cwd:
        print("--verify needs --cwd: the folder to run the command in", file=sys.stderr)
        return 1
    orch = None if alone(options) else make_orchestrator(settings)
    try:
        task_id = store.create_task(args.goal, cwd, options)
    except FolderBusy as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Task {task_id} started")
    return await _finish(store, task_id, executor, lambda ex: Harness(settings, store, orch, ex).run_task(
        args.goal, cwd, task_id=task_id))


async def _resume(args, settings: Settings) -> int:
    store = Store(settings.db_path)
    task = store.task(args.task_id)
    options = task["options"] if task else {"mock": True}  # an unknown id is reported below
    if why := cannot_run(settings, options):
        print(why, file=sys.stderr)
        return 1
    executor = executor_for(settings, options)
    orch = None if alone(options) else make_orchestrator(settings)
    try:
        if args.cmd == "answer":
            submit_answers(store, args.task_id, _ask_user(open_questions(store, args.task_id) if task else []))
        else:
            claim(store, args.task_id, args.force)
    except CannotResume as e:
        print(e, file=sys.stderr)
        return 1
    return await _finish(store, args.task_id, executor, lambda ex: Harness(settings, store, orch, ex).resume_task(
        args.task_id, claimed=True))


async def _finish(store: Store, task_id: str, executor, go) -> int:
    """Run or resume a task to its end, and print how it went."""
    try:
        async with executor:
            _, res = await go(executor)
    except BaseException as e:
        if store.task(task_id)["status"] == "running":  # the executor didn't even start
            pause(store, task_id, e)
        print(f"\nTask {task_id}: {store.task(task_id)['status'].upper()}\n\n{store.task(task_id)['result']}", file=sys.stderr)
        at = store.task(task_id)["resume_at"]
        if at:
            print(f"If the dashboard (harness serve) is running then, it carries on by itself at "
                  f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(at))}.", file=sys.stderr)
        if isinstance(e, Exception):
            return 2
        raise
    if store.task(task_id)["status"] == "waiting":
        print(f"\nTask {task_id}: WAITING. Claude has questions before it starts:\n")
        for q in open_questions(store, task_id):
            print(f"  {q['question']}\n    " + " / ".join(o + (" (suggested)" if o == q["suggested"] else "") for o in q["options"]))
        print(f"\nAnswer them on the dashboard, or with: harness answer {task_id}")
        return 3
    print(f"\nTask {task_id}: {'PASSED' if res.passed else 'FAILED'}\n")
    print(res.result)
    if cited := sources.tally(store.events(task_id)):
        print("\nCited sources: " + ", ".join(f"{n} {k}" for k, n in cited.items() if n))
    if line := _tried_out(store, task_id):
        print("\n" + line)
    for f in briefing.cut_files(store.events(task_id)):
        print(f"\nWarning: Claude saw only {f['shown']} of the {f['size']} characters in {f['path']}. Shorten it, or split off what isn't a rule.")
    if used := _usage(store, task_id):
        print("\n" + used)
    print(f"\nSee the full trace with: harness show {task_id}")
    return 0 if res.passed else 1


def _tried_out(store: Store, task_id: str) -> str:
    """One line on whether anybody used the result, and where the evidence is."""
    t = tryout.last(store.events(task_id))
    if not t or t["outcome"] == "skipped":
        return ""
    said = {"works": "Tried out like its user would: works.", "problems": "Tried out like its user would: problems found.",
            "not_tried": f"NOT tried out by anybody: {t['why']}"}[t["outcome"]]
    return said + (f" Evidence: {tryout.place(store, task_id) / t['folder']}" if t["files"] else "")


def _usage(store: Store, task_id: str) -> str:
    """One line on what a task used. Empty for a task from before this was counted."""
    names = {"claude": ("Claude", "call"), "antigravity": ("Antigravity", "run"), "verify": ("verify command", "run")}
    used = store.usage(task_id)
    if not used:
        return ""
    if store.task(task_id)["options"].get("route", {}).get("way") == "direct":
        used = {"claude": {"calls": 0, "seconds": 0}, **used}
    return "Used: " + ", ".join(
        f"{names[who][0]} {u['calls']} {names[who][1]}{'' if u['calls'] == 1 else 's'} ({u['seconds']:.0f}s)"
        for who in names if (u := used.get(who)))


def _ask_user(questions: list[dict]) -> list[str]:
    """Ask on the terminal. A number picks an option, Enter takes the suggested one, anything else is the answer."""
    out = []
    for q in questions:
        print(f"\n{q['question']}")
        for i, o in enumerate(q["options"], 1):
            print(f"  {i}. {o}" + ("  (suggested)" if o == q["suggested"] else ""))
        try:
            got = input("Number, your own answer, or Enter for the suggested one: ").strip()
        except EOFError:
            got = ""
        out.append(q["options"][int(got) - 1] if got.isdecimal() and 1 <= int(got) <= len(q["options"]) else got)
    return out


def _undo(args, settings: Settings) -> int:
    from .restore import RestoreError, undo

    store, redo = Store(settings.db_path), args.cmd == "redo"
    try:
        plan = undo(store, args.task_id, redo, preview=True)
        for key, what in (("write", "put back"), ("delete", "delete"), ("kept", "keep (changed since)"),
                          ("nested", "leave alone (a git repository of its own)")):
            for path in plan[key]:
                print(f"  {what}: {path}")
        if not plan["write"] and not plan["delete"]:
            print("There is nothing to put back.")
            return 0
        if not args.yes:
            try:
                if input("Go ahead? [y/N] ").strip().lower() not in ("y", "yes"):
                    return 1
            except EOFError:
                return 1
        done = undo(store, args.task_id, redo)
    except RestoreError as e:
        print(e, file=sys.stderr)
        return 1
    for path in done["failed"]:
        print(f"Could not be put back (open in another program?): {path}", file=sys.stderr)
    print("Done. Bring the changes back with: harness redo " + args.task_id if not redo else "Done. The changes are back.")
    return 1 if done["failed"] else 0


def _show(args, settings: Settings) -> int:
    store = Store(settings.db_path)
    task = store.task(args.task_id)
    if not task:
        print(f"No task {args.task_id}", file=sys.stderr)
        return 1
    print(f"[{task['status']}] {task['goal']}")
    if used := _usage(store, args.task_id):
        print(used)
    nodes = store.nodes(args.task_id)
    events = store.events(args.task_id)
    for n in nodes:
        indent = "  " * (n["depth"] + 1)
        print(f"{indent}- ({n['kind'] or '?'}, {n['status']}) {n['goal']}")
        for e in (e for e in events if e["node_id"] == n["id"]):
            p = e["payload"]
            if e["phase"] == "check":
                print(f"{indent}    check #{p['attempt']}: {'pass' if p['passed'] else 'fail'} - {p['feedback'] or p['summary']}"[:300])
            elif e["phase"] == "probe_result":
                print(f"{indent}    executor #{p['attempt']}: {p['output'][:200]!r}")
    return 0


def _list(args, settings: Settings) -> int:
    tasks = Store(settings.db_path).tasks()
    if not tasks:
        print("No tasks yet. Start one on the dashboard (harness serve) or with: harness run \"...\"")
    for t in tasks:
        print(f"{t['id']}  {t['status']:<9}  {t['goal'][:80]}")
    return 0


def _lessons(args, settings: Settings) -> int:
    from .learning import win_rate

    lessons = Store(settings.db_path).lessons(None if args.all else "active")
    if not lessons:
        print("No lessons yet. They appear after the first task finishes.")
    for les in lessons:
        tag = "" if les["status"] == "active" else " [retired]"
        print(f"{les['id']}  used {les['uses']:>2}x  success {round(win_rate(les) * 100):>3}%{tag}\n"
              f"    {les['text']}\n    when: {les['applies_when']}")
    return 0


def _checks(args, settings: Settings) -> int:
    from . import checks as checklib

    store = Store(settings.db_path)
    if args.ccmd == "add":
        spec = {"pattern": args.pattern or "", "glob": args.glob or [], "path": args.path or "",
                "contains": args.contains or [], "examples": {"bad": args.bad or [], "good": args.good or []}}
        try:
            cid = checklib.create(store, args.kind, spec, args.message, args.scope, args.applies_when or "",
                                  args.stage or "", args.lesson, None, "added from the command line")
        except checklib.CheckError as e:
            print(f"Not added: {e}", file=sys.stderr)
            return 1
        c = store.check(cid)
        print(f"Added check {cid} ({c['kind']}, {c['stage']}, {c['scope']}).")
        return 0
    if args.ccmd in ("retire", "restore"):
        if not store.check(args.check_id):
            print(f"No check {args.check_id}", file=sys.stderr)
            return 1
        store.set_check_status(args.check_id, "retired" if args.ccmd == "retire" else "active", None,
                               "from the command line")
        print(f"Check {args.check_id} {'retired' if args.ccmd == 'retire' else 'restored'}.")
        return 0
    rows = store.checks(None if getattr(args, "all", False) else "active")
    if not rows:
        print("No automatic checks yet. Add one with: harness checks add --help")
    for c in rows:
        sp = c["spec"]
        what = (f"forbid /{sp['pattern']}/ in {', '.join(sp['glob'])}" if c["kind"] == "forbid"
                else f"require {sp['path']}" + (f" mentioning {', '.join(sp['contains'])}" if sp["contains"] else "")
                + (f" matching /{sp['pattern']}/" if sp["pattern"] else ""))
        tag = "" if c["status"] == "active" else " [retired]"
        print(f"{c['id']}  ran {c['runs']:>3}x  caught {c['catches']:>3}x  {c['stage']:<5}  {c['scope']}{tag}\n"
              f"    {c['message']}\n    {what}" + (f"\n    when: {c['applies_when']}" if c["applies_when"] else "")
              + (f"\n    lesson: {c['lesson_id']}" if c["lesson_id"] else ""))
    return 0


async def _practice_run(args, settings: Settings) -> int:
    from .practice import format_report, load_suite, run_round, scorecard

    tasks = load_suite(args.suite, args.only.split(",") if args.only else None)
    store = Store(settings.db_path)
    executor = executor_for(settings, {"mock": args.mock})
    print(f"Practice round: {len(tasks)} tasks. Workspaces under {settings.workspace_root}/")

    def progress(t, passed, runs):
        print(f"  {'PASS' if passed else 'FAIL'}  {t.id}  ({runs} executor run{'s' if runs != 1 else ''})")

    async with executor:
        await run_round(settings, store, lambda: make_orchestrator(settings), executor, tasks,
                        label=args.label or "", on_progress=progress)
    print()
    print(format_report(scorecard(store)))
    return 0


async def _doctor(args, settings: Settings) -> int:
    """Check that Claude and Antigravity are reachable, with fixes for what isn't."""
    import shutil
    import subprocess

    ok = True

    def line(good, label, detail=""):
        nonlocal ok
        ok = ok and good is not False
        mark = {True: "OK  ", False: "FAIL", None: "WARN"}[good]
        print(f"[{mark}] {label}" + (f"\n       {detail}" if detail else ""))

    print(f"Python {sys.version.split()[0]} on {sys.platform}")
    line(True if settings.config_file else None, "config file",
         str(settings.config_file) if settings.config_file else "no harness.toml here; using defaults and environment variables")
    line(True, f"Claude backend: {settings.backend}, model {settings.model}, effort {settings.effort}")

    if settings.backend == "claude-code":
        exe = shutil.which(settings.claude_command[0])
        line(bool(exe), "Claude Code CLI found", exe or "install Claude Code, then run `claude` once and log in with your Claude account")
        if exe:
            v = subprocess.run([exe, "--version"], capture_output=True, encoding="utf-8", errors="replace")
            line(v.returncode == 0, "Claude Code version", (v.stdout or v.stderr).strip())
            if os.environ.get("ANTHROPIC_API_KEY"):
                line(None, "ANTHROPIC_API_KEY is set",
                     "the harness hides it from Claude Code so your subscription is used, but other tools may bill the API")
            if not args.quick:
                from pydantic import BaseModel

                from .orchestrator import ClaudeCodeOrchestrator

                class Pong(BaseModel):
                    answer: int

                try:
                    pong = await ClaudeCodeOrchestrator(settings)._ask("What is 2 + 3? Answer in the JSON field 'answer'.", Pong)
                    line(pong.answer == 5, "Claude answers through your subscription", f"2 + 3 = {pong.answer}")
                except Exception as e:
                    line(False, "Claude answers through your subscription",
                         f"{e}\n       Run `claude` in a terminal and log in (/login), then try again.")
    else:
        line(bool(os.environ.get("ANTHROPIC_API_KEY")), "ANTHROPIC_API_KEY set", "needed for backend = 'api'")

    if not settings.agy_command:
        line(False, "agy-bridge command", "set agy_bridge_command in harness.toml (copy it from your MCP client config)")
    else:
        exe = shutil.which(settings.agy_command[0])
        line(bool(exe), f"agy-bridge launcher found: {settings.agy_command[0]}", exe or "not on PATH; use the full path")
        if exe:
            try:
                async with AgyBridgeExecutor(settings.agy_command, settings.agy_model) as ex:
                    names = await asyncio.wait_for(ex.tool_names(), 60)
                need = {"delegate", "follow_up"}
                line(need <= set(names), "agy-bridge MCP server starts and offers delegate + follow_up",
                     "tools: " + ", ".join(sorted(names)))
            except Exception as e:
                line(False, "agy-bridge MCP server starts", f"{type(e).__name__}: {e}")
    print("\nAll good." if ok else "\nFix the FAIL lines above, then run `harness doctor` again.")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    # Windows consoles may not be UTF-8; never crash on printing a character.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="harness", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a task")
    r.add_argument("goal", nargs="?", help="what to achieve (or use --goal-file)")
    r.add_argument("--goal-file", help="read the goal from a UTF-8 text file, for long specs")
    r.add_argument("--cwd", help="working directory for the executor")
    r.add_argument("--who", choices=["auto", "team", "claude", "antigravity"], default="auto",
                   help="auto (default): like team, but a small task with --verify goes to Antigravity first and Claude steps "
                   "in when needed. team: Claude plans and checks, Antigravity does the work. claude or antigravity: that one "
                   "does the whole task alone, without a second opinion")
    r.add_argument("--mock", action="store_true", help="dry run: Claude plans and checks, but nobody does the work "
                   "(no Antigravity needed, no files changed)")
    r.add_argument("--verify", help="command the harness runs in --cwd to check the work, e.g. \"python -m pytest -q\"; "
                   "it must exit 0 for the task to pass")
    r.add_argument("--questions", choices=["ask", "assume", "off"], default="off",
                   help="if the goal is unclear: 'ask' waits for your answers (harness answer), 'assume' goes with "
                   "Claude's own suggestions; default: off")
    r.add_argument("--auto-resume", action="store_true",
                   help="after a Claude usage limit, carry on by itself if the dashboard (harness serve) is running")
    an = sub.add_parser("answer", help="answer a waiting task's questions and start it")
    an.add_argument("task_id")
    rs = sub.add_parser("resume", help="carry on with a paused task")
    rs.add_argument("task_id")
    rs.add_argument("--force", action="store_true",
                    help="also take over a task still marked running because its window or computer was closed")
    for name, text in (("undo", "put a task's folder back to how it was before the task"),
                       ("redo", "bring back the changes that undo took away")):
        u = sub.add_parser(name, help=text)
        u.add_argument("task_id")
        u.add_argument("--yes", action="store_true", help="don't ask first")
    s = sub.add_parser("show", help="show a task's trace")
    s.add_argument("task_id")
    sub.add_parser("list", help="list recent tasks")
    ls = sub.add_parser("lessons", help="show the playbook of lessons")
    ls.add_argument("--all", action="store_true", help="include retired lessons")
    ck = sub.add_parser("checks", help="automatic checks enforced after every executor run")
    cks = ck.add_subparsers(dest="ccmd")
    ckl = cks.add_parser("list", help="show checks")
    ckl.add_argument("--all", action="store_true", help="include retired checks")
    cka = cks.add_parser("add", help="add a check",
                         description="Examples:\n"
                         "  harness checks add forbid -m \"Don't swallow errors with a bare except\" "
                         "--pattern \"^\\s*except\\s*:\" --glob \"*.py\" --bad \"except:\" --good \"except ValueError:\"\n"
                         "  harness checks add require -m \"Research answers go in answer.md with sources\" "
                         "--path answer.md --contains http --applies-when research",
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    cka.add_argument("kind", choices=["forbid", "require"])
    cka.add_argument("-m", "--message", required=True, help="the rule in words, shown to the executor when it fails")
    cka.add_argument("--pattern", help="regular expression (forbid: must not match; require: must match)")
    cka.add_argument("--glob", action="append", help="forbid: file pattern to search, e.g. *.py (repeatable)")
    cka.add_argument("--path", help="require: file that must exist, relative to the working folder")
    cka.add_argument("--contains", action="append", help="require: word the file must mention (repeatable)")
    cka.add_argument("--scope", default="global", help="'global' (default) or 'project:<folder>'")
    cka.add_argument("--applies-when", help="keywords the task goal must share; default: every task")
    cka.add_argument("--stage", choices=["probe", "final"], help="when to run it (default: forbid=probe, require=final)")
    cka.add_argument("--lesson", help="id of the lesson this check enforces")
    cka.add_argument("--bad", action="append", help="example the check must flag (repeatable)")
    cka.add_argument("--good", action="append", help="example the check must allow (repeatable)")
    for name in ("retire", "restore"):
        cks.add_parser(name, help=f"{name} a check").add_argument("check_id")
    d = sub.add_parser("doctor", help="check that Claude and Antigravity are set up")
    d.add_argument("--quick", action="store_true", help="skip the test call to Claude")
    pr = sub.add_parser("practice", help="graded practice rounds and the scorecard")
    prs = pr.add_subparsers(dest="pcmd", required=True)
    prr = prs.add_parser("run", help="run a practice round")
    prr.add_argument("--only", help="comma-separated task ids")
    prr.add_argument("--suite", help="folder of practice .toml files (default: built-in suite)")
    prr.add_argument("--label", help="a note for this round, e.g. 'after prompt change'")
    prr.add_argument("--mock", action="store_true", help="fake the executor (tasks will fail; tests the plumbing)")
    prs.add_parser("report", help="print the scorecard")
    v = sub.add_parser("serve", help="open the local dashboard")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--host", default="127.0.0.1", help="keep this on localhost unless you know why")
    m = sub.add_parser("mcp", help="MCP server for Claude Desktop (stdio)")
    m.add_argument("--home", help="the Harness folder (where harness.toml and harness.db live)")
    m.add_argument("--url", default=os.environ.get("HARNESS_URL", "http://127.0.0.1:8765"),
                   help="dashboard address (default http://127.0.0.1:8765)")
    m.add_argument("--no-autostart", action="store_true", help="don't start `harness serve` if it isn't running")
    args = parser.parse_args(argv)

    if args.cmd == "mcp":
        # Before Settings: --home changes the folder harness.toml is read from.
        from .mcp_server import run as run_mcp

        run_mcp(args.home, args.url, autostart=not args.no_autostart)
        return 0

    settings = Settings.from_env()
    if args.cmd == "run":
        return asyncio.run(_run(args, settings))
    if args.cmd in ("resume", "answer"):
        return asyncio.run(_resume(args, settings))
    if args.cmd == "serve":
        from .server import serve

        serve(args.host, args.port)
        return 0
    if args.cmd == "doctor":
        return asyncio.run(_doctor(args, settings))
    if args.cmd == "practice":
        if args.pcmd == "run":
            return asyncio.run(_practice_run(args, settings))
        from .practice import format_report, scorecard

        print(format_report(scorecard(Store(settings.db_path))))
        return 0
    if args.cmd == "lessons":
        return _lessons(args, settings)
    if args.cmd == "checks":
        return _checks(args, settings)
    if args.cmd in ("undo", "redo"):
        return _undo(args, settings)
    if args.cmd == "show":
        return _show(args, settings)
    return _list(args, settings)


if __name__ == "__main__":
    raise SystemExit(main())
