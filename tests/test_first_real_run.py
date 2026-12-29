"""Problems found when the harness built a real project (photosheet) with Claude and Antigravity."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from harness import evidence
from harness.checks import snapshot
from harness.config import Settings
from harness.executor import ExecResult
from harness.loop import Harness
from harness.mcp_server import summarize_task
from harness.orchestrator import SYSTEM, Check, Composition, Proposal
from harness.store import Store

APP = Path(__file__).parents[1] / "harness" / "static" / "app.js"


class Writer:
    def __init__(self, ws, files):
        self.ws, self.files, self.runs = ws, files, 0

    async def run(self, prompt, cwd=None):
        self.runs += 1
        for name, text in self.files.items():
            (self.ws / name).write_text(text, encoding="utf-8")
        return ExecResult("done", "s1")

    async def follow_up(self, session_id, prompt, cwd=None):
        return await self.run(prompt, cwd)


class Judge:
    """Asks to see `wanted`, then passes only if the end of the file is in the evidence."""

    def __init__(self, wanted):
        self.wanted, self.seen = wanted, []

    async def propose(self, goal, context, depth, max_depth, max_subtasks, lessons=""):
        return Proposal(approach="a", kind="atomic", instructions="do it", success_criteria=["ok"], subgoals=[])

    async def check(self, goal, proposal, output, evidence="", sources=""):
        self.seen.append(evidence)
        ok = "THE END" in evidence
        return Check(passed=ok, summary="s", feedback="" if ok else "can't see the end", show_files=[] if ok else self.wanted)

    async def compose(self, goal, children):
        return Composition(passed=True, result="r", gaps="")


def run(tmp_path, files, wanted, attempts=2):
    ws = tmp_path / "ws"
    ws.mkdir()
    s = Settings(db_path=str(tmp_path / "h.db"), learn=False, max_attempts=attempts, restore_points=False)
    store, judge, ex = Store(s.db_path), Judge(wanted), Writer(ws, files)
    task_id, res = asyncio.run(Harness(s, store, judge, ex).run_task("goal", str(ws)))
    return store.events(task_id), judge, ex, res


LONG = "x = 1\n" * 5000 + "# THE END\n"


def test_cut_files_are_shown_to_claude_instead_of_running_the_executor_again(tmp_path):
    events, judge, ex, res = run(tmp_path, {"big.py": LONG}, ["big.py"])
    assert res.passed and ex.runs == 1 and len(judge.seen) == 2
    assert "[cut:" in judge.seen[0] and "THE END" not in judge.seen[0]
    shown = [e["payload"] for e in events if e["phase"] == "show_files"]
    assert shown == [{"attempt": 1, "files": ["big.py"]}]
    checks = [e["payload"] for e in events if e["phase"] == "check"]
    assert len(checks) == 1 and checks[0]["passed"] and "show_files" not in checks[0]


def test_claude_is_asked_again_only_once_per_run(tmp_path):
    _, judge, ex, res = run(tmp_path, {"big.py": "x = 1\n"}, ["big.py"], attempts=1)
    assert not res.passed and ex.runs == 1 and len(judge.seen) == 2


@pytest.mark.parametrize("wanted", [["other.py"], ["../secret.txt"], [".env"]])
def test_only_changed_files_that_are_not_private_can_be_asked_for(tmp_path, wanted):
    (tmp_path / "secret.txt").write_text("outside")
    _, judge, _, _ = run(tmp_path, {"a.py": "a", ".env": "KEY=hidden"}, wanted, attempts=1)
    assert len(judge.seen) == 1 and "hidden" not in judge.seen[0] and "outside" not in judge.seen[0]


def test_every_file_gets_a_share_of_the_evidence(tmp_path):
    for i in range(12):
        (tmp_path / f"f{i:02}.py").write_text(f"# file {i}\n" + "y = 2\n" * 5000, newline="\n")
    (tmp_path / "small.py").write_text("tiny = True\n")
    text = evidence.collect(tmp_path, {}, snapshot(tmp_path), {})["text"]
    assert all(f"# file {i}\n" in text for i in range(12)) and "tiny = True" in text
    assert "Content not shown" not in text and len(text) < evidence.TOTAL + 3000


def _task(plan, kids, status="running"):
    nodes = [{"id": "r", "parent_id": None, "kind": "split", "status": status, "goal": "G", "created_at": 1}]
    nodes += [{"id": f"k{i}", "parent_id": p, "kind": "atomic", "status": s, "goal": g, "created_at": 10 + i}
              for i, (p, s, g) in enumerate(kids)]
    events = [{"node_id": "r", "actor": "orchestrator", "phase": "propose", "ts": 5, "payload": {"subgoals": plan}}]
    return {"task": {"id": "t", "goal": "G" * 5000, "status": status, "created_at": 1, "finished_at": 9, "result": None},
            "nodes": nodes, "events": events}


def test_mcp_progress_counts_the_whole_plan_and_names_the_current_step():
    plan = [f"【Step {i}】 long text" for i in range(1, 7)]
    kids = [("r", "succeeded", plan[0]), ("r", "succeeded", plan[1]), ("r", "succeeded", plan[2]), ("r", "running", plan[3])]
    out = summarize_task(_task(plan, kids), "http://x")
    assert out["steps"] == {"total": 6, "running": 1, "succeeded": 3, "failed": 0, "not_started": 2, "now": "Step 4"}
    assert len(out["goal"]) <= 600


def test_mcp_progress_does_not_count_the_parts_of_a_step():
    kids = [("r", "succeeded", "a"), ("r", "succeeded", "b"), ("k1", "failed", "b1"), ("k1", "succeeded", "b2")]
    out = summarize_task(_task(["a", "b"], kids, status="succeeded"), "http://x")
    assert out["steps"] == {"total": 2, "running": 0, "succeeded": 2, "failed": 0, "not_started": 0}


def test_claude_writes_in_the_users_language():
    assert "language of the user's goal" in SYSTEM


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_titles_are_short():
    src = APP.read_text(encoding="utf-8")
    code = src[src.index("function titleOf"):src.index("// ---- a little Markdown")]
    one = next(line for line in src.splitlines() if line.startswith("const oneLine"))
    calls = ["titleOf('# 照片表產生器 規格\\n\\n請在工作資料夾')", "titleOf('Fix the bug\\nin a.py')", "titleOf('#hashtag idea')",
             "stepTitle('【里程碑 1：核心】工作資料夾裡有…')", "stepTitle('Write the README\\nwith examples')"]
    out = subprocess.run(["node", "-e", f"{one}\nconst T = (s) => s;\n{code}\nconsole.log(JSON.stringify([{','.join(calls)}]))"],
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    assert json.loads(out) == ["照片表產生器 規格", "Fix the bug in a.py", "#hashtag idea", "里程碑 1：核心", "Write the README"]
