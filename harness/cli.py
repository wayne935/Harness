"""Command line entry point.

    harness run "Write a CLI that counts words in a file" --cwd ~/scratch/demo
    harness run "..." --mock            # no Antigravity needed; executor is faked
    harness show <task_id>              # print the Propose/Probe/Compose tree
    harness list                        # recent tasks
    harness lessons [--all]             # the team's playbook (Level 2 learning)
    harness practice run [--only a,b]   # step 4: a graded practice round
    harness practice report             # scorecard across rounds
    harness serve [--port 8765]         # local dashboard at http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from .config import Settings
from .executor import AgyBridgeExecutor, MockExecutor
from .loop import Harness
from .orchestrator import ClaudeOrchestrator
from .store import Store


async def _run(args, settings: Settings) -> int:
    store = Store(settings.db_path)
    executor = MockExecutor() if args.mock else AgyBridgeExecutor(settings.agy_command, settings.agy_model)
    cwd = os.path.abspath(os.path.expanduser(args.cwd)) if args.cwd else None
    async with executor:
        harness = Harness(settings, store, ClaudeOrchestrator(settings), executor)
        task_id, res = await harness.run_task(args.goal, cwd)
    print(f"\nTask {task_id}: {'PASSED' if res.passed else 'FAILED'}\n")
    print(res.result)
    print(f"\nSee the full trace with: harness show {task_id}")
    return 0 if res.passed else 1


def _show(args, settings: Settings) -> int:
    store = Store(settings.db_path)
    task = store.task(args.task_id)
    if not task:
        print(f"No task {args.task_id}", file=sys.stderr)
        return 1
    print(f"[{task['status']}] {task['goal']}")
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
    for t in Store(settings.db_path).tasks():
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


async def _practice_run(args, settings: Settings) -> int:
    from .practice import format_report, load_suite, run_round, scorecard

    tasks = load_suite(args.suite, args.only.split(",") if args.only else None)
    store = Store(settings.db_path)
    executor = MockExecutor() if args.mock else AgyBridgeExecutor(settings.agy_command, settings.agy_model)
    print(f"Practice round: {len(tasks)} tasks. Workspaces under {settings.workspace_root}/")

    def progress(t, passed, runs):
        print(f"  {'PASS' if passed else 'FAIL'}  {t.id}  ({runs} executor run{'s' if runs != 1 else ''})")

    async with executor:
        await run_round(settings, store, lambda: ClaudeOrchestrator(settings), executor, tasks,
                        label=args.label or "", on_progress=progress)
    print()
    print(format_report(scorecard(store)))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harness", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a task")
    r.add_argument("goal")
    r.add_argument("--cwd", help="working directory for the executor")
    r.add_argument("--mock", action="store_true", help="fake the executor (no Antigravity needed)")
    s = sub.add_parser("show", help="show a task's trace")
    s.add_argument("task_id")
    sub.add_parser("list", help="list recent tasks")
    ls = sub.add_parser("lessons", help="show the playbook of lessons")
    ls.add_argument("--all", action="store_true", help="include retired lessons")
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
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    if args.cmd == "run":
        return asyncio.run(_run(args, settings))
    if args.cmd == "serve":
        from .server import serve

        serve(args.host, args.port)
        return 0
    if args.cmd == "practice":
        if args.pcmd == "run":
            return asyncio.run(_practice_run(args, settings))
        from .practice import format_report, scorecard

        print(format_report(scorecard(Store(settings.db_path))))
        return 0
    if args.cmd == "lessons":
        return _lessons(args, settings)
    if args.cmd == "show":
        return _show(args, settings)
    return _list(args, settings)


if __name__ == "__main__":
    raise SystemExit(main())
