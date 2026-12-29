"""Step 4: practice rounds and the scorecard.

A practice suite is a folder of TOML files, one task each (see `practice_suite/`):

    id = "fix-median"
    category = "coding"            # or "research"
    title = "Find and fix a bug"
    goal = "..."                   # what the team is asked to do

    [grade]                        # all optional; every check present must pass
    command = "{python} -m pytest -q"   # run in the workspace, pass = exit code 0
    files = ["stats.py"]                # must exist
    file = "answer.md"                  # the file `contains` and `rubric` look at
    contains = ["GIL"]                  # case-insensitive substrings
    rubric = "..."                      # Claude grades the file against it, separately from the team

    [files]                        # written into a fresh workspace before the task starts
    "tests/test_stats.py" = "..."

A round runs every task in a brand-new folder, grades it objectively, and
feeds that grade into the learning loop. Rerun rounds over time and the
scorecard shows whether the team is getting better.
"""

from __future__ import annotations

import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .evidence import run_command
from .loop import team_unavailable, Harness, NodeResult
from .store import Store

DEFAULT_SUITE = Path(__file__).with_name("practice_suite")


@dataclass
class PracticeTask:
    id: str
    category: str
    title: str
    goal: str
    grade: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)


def load_suite(path: Path | str | None = None, only: list[str] | None = None) -> list[PracticeTask]:
    folder = Path(path) if path else DEFAULT_SUITE
    tasks = []
    for f in sorted(folder.glob("*.toml")):
        d = tomllib.loads(f.read_text(encoding="utf-8-sig"))
        t = PracticeTask(id=d["id"], category=d.get("category", "coding"), title=d.get("title", d["id"]),
                         goal=d["goal"].strip(), grade=d.get("grade", {}), files=d.get("files", {}))
        if not only or t.id in only:
            tasks.append(t)
    if only and len(tasks) != len(set(only)):
        missing = set(only) - {t.id for t in tasks}
        raise ValueError(f"Unknown practice task(s): {', '.join(sorted(missing))}")
    return tasks


def prepare_workspace(root: Path, round_id: str, task: PracticeTask) -> Path:
    ws = (root / round_id / task.id).resolve()
    ws.mkdir(parents=True, exist_ok=False)
    for rel, content in task.files.items():
        target = (ws / rel).resolve()
        if ws not in target.parents:
            raise ValueError(f"{task.id}: setup file escapes the workspace: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return ws


async def grade(task: PracticeTask, ws: Path, orch, timeout: int, timed=None) -> tuple[bool, str]:
    """Run every check the task defines. Returns (passed, notes)."""
    g, ok, notes = task.grade, True, []

    for rel in g.get("files", []):
        if not (ws / rel).is_file():
            ok = False
            notes.append(f"missing file: {rel}")

    if g.get("command"):
        code, out = await run_command(g["command"], ws, timeout)
        ok = ok and code == 0
        notes.append(f"$ {g['command']} {out}" if code is None
                     else f"$ {g['command']} -> exit {code}\n{out[-1500:].strip()}")

    text = None
    if g.get("file"):
        p = ws / g["file"]
        text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        missing = [w for w in g.get("contains", []) if w.lower() not in text.lower()]
        if missing:
            ok = False
            notes.append(f"{g['file']} does not mention: {', '.join(missing)}")

    if g.get("rubric"):
        if not text:
            ok = False
            notes.append("rubric: nothing to grade")
        elif not hasattr(orch, "grade"):
            notes.append("rubric: skipped (orchestrator has no grader)")
        else:
            call = orch.grade(task.goal, g["rubric"], text)
            verdict = await (timed(call) if timed else call)
            ok = ok and verdict.passed
            notes.append(f"rubric: {'pass' if verdict.passed else 'fail'} - {verdict.notes}")

    return ok, "\n".join(notes) or "no checks defined"


async def run_round(settings: Settings, store: Store, make_orch, executor, tasks: list[PracticeTask],
                    label: str = "", round_id: str | None = None, on_progress=None) -> str:
    """Run one practice round. `executor` must already be entered (async with)."""
    round_id = round_id or store.create_round(label)
    try:
        await _run_tasks(settings, store, make_orch, executor, tasks, round_id, on_progress)
    except BaseException:  # stopped, or the team can't work now
        store.finish_round(round_id, "stopped")
        raise
    store.finish_round(round_id)
    return round_id


async def _run_tasks(settings, store, make_orch, executor, tasks, round_id, on_progress) -> None:
    for t in tasks:
        started = time.time()
        task_id, self_passed, passed, notes = None, None, False, ""
        try:
            ws = prepare_workspace(settings.workspace_root, round_id, t)
            orch = make_orch()
            harness = Harness(settings, store, orch, executor)
            goal = f"[practice: {t.id}] {t.goal}\n\nWork only inside the current working directory."

            async def grader(tid: str, res: NodeResult, _t=t, _ws=ws, _orch=orch):
                return await grade(_t, _ws, _orch, settings.grade_timeout,
                                   lambda call: harness._timed(tid, "claude", "grade", call))

            task_id, res = await harness.run_task(goal, str(ws), grader=grader)
            passed = res.passed
            for e in store.events(task_id):
                if e["phase"] == "grade":
                    self_passed, notes = e["payload"]["self_passed"], e["payload"]["notes"]
        except Exception as e:  # one broken task must not stop the round
            if team_unavailable(e):  # but a usage limit would fail all the rest, and say nothing about the team
                raise
            notes = f"{type(e).__name__}: {e}"
        runs = sum(1 for e in store.events(task_id) if e["phase"] == "probe_result") if task_id else 0
        store.add_result(round_id, t.id, t.category, task_id, passed, self_passed, runs, time.time() - started, notes)
        if on_progress:
            on_progress(t, passed, runs)


def scorecard(store: Store) -> dict:
    """Everything the CLI report and the dashboard need."""
    rounds = []
    for r in store.rounds():
        res = store.round_results(r["id"])
        n = len(res)
        rounds.append({
            **r,
            "results": res,
            "n": n,
            "passed": sum(x["passed"] for x in res),
            "pass_rate": (sum(x["passed"] for x in res) / n) if n else None,
            "avg_runs": (sum(x["runs"] for x in res) / n) if n else None,
            "avg_seconds": (sum(x["seconds"] for x in res) / n) if n else None,
            "overconfident": sum(1 for x in res if x["self_passed"] and not x["passed"]),
        })
    ids = sorted({x["practice_id"] for r in rounds for x in r["results"]})
    return {"rounds": rounds, "practice_ids": ids}


def format_report(card: dict) -> str:
    rounds = [r for r in card["rounds"] if r["n"]]
    if not rounds:
        return "No practice rounds yet. Run one with: harness practice run"
    lines = ["round        date              pass    runs/task  sec/task  overconfident  lessons"]
    for r in rounds:
        lines.append(
            f"{r['id']}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['started_at']))}  "
            f"{r['passed']}/{r['n']:<4}  {r['avg_runs']:>9.1f}  {r['avg_seconds']:>8.0f}  "
            f"{r['overconfident']:>13}  {r['lessons_active']:>7}"
        )
    lines += ["", "task" + " " * 22 + "  ".join(r["id"][:4] for r in rounds)]
    for pid in card["practice_ids"]:
        row = []
        for r in rounds:
            hit = next((x for x in r["results"] if x["practice_id"] == pid), None)
            row.append(" -- " if not hit else (" ok " if hit["passed"] else "FAIL"))
        lines.append(f"{pid:<26}" + "  ".join(row))
    if any(r["status"] == "stopped" for r in rounds):
        lines += ["", "Rounds that stopped early are listed but not compared: "
                  + ", ".join(r["id"] for r in rounds if r["status"] == "stopped")]
    full = [r for r in rounds if r["status"] == "finished"]
    if len(full) >= 2:
        a, b = full[-2], full[-1]
        lines += ["", f"Last round vs previous: pass rate {a['pass_rate']:.0%} -> {b['pass_rate']:.0%}, "
                      f"runs per task {a['avg_runs']:.1f} -> {b['avg_runs']:.1f}"]
    return "\n".join(lines)
