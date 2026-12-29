"""Evidence-based checking, pause/resume, and replanning after failures."""

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness import checks as checklib
from harness import evidence
from harness.config import Settings
from harness.executor import ExecResult
from harness.loop import CannotResume, Harness
from harness.orchestrator import Check, Composition, Proposal, Replan
from harness.server import create_app
from harness.store import Store
from test_loop import ScriptedOrchestrator

OK_CMD = '{python} -c "import app"'


class FileExecutor:
    """Runs a script of steps; each is {file: content} to write, or an Exception text for an error result."""

    def __init__(self, ws, steps):
        self.ws, self.steps, self.calls = Path(ws), list(steps), []

    async def _go(self, kind, text):
        self.calls.append((kind, text))
        step = self.steps.pop(0) if self.steps else {}
        if isinstance(step, str):
            return ExecResult(step, is_error=True)
        for rel, content in step.items():
            (self.ws / rel).write_text(content, encoding="utf-8")
        return ExecResult("All done, 12 tests pass.", "s1")

    async def run(self, prompt, cwd):
        return await self._go("run", prompt)

    async def follow_up(self, session_id, question, cwd):
        return await self._go("follow_up", question)


def setup(tmp_path, steps, checks=(), **kw):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    s = Settings(db_path=tmp_path / "h.db", retry_delay=0, **kw)
    store, orch, ex = Store(s.db_path), ScriptedOrchestrator(list(checks)), FileExecutor(ws, steps)
    return Harness(s, store, orch, ex), store, orch, ex, ws


def phases(store, task_id):
    return [e["phase"] for e in store.events(task_id)]


# --- evidence ------------------------------------------------------------------
def test_claude_is_told_when_nothing_was_written(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [{}])
    asyncio.run(h.run_task("write app.py", str(ws)))
    assert "NONE. No file was added" in orch.evidence[0]


def test_evidence_shows_added_modified_and_deleted_files(tmp_path):
    (tmp_path / "old.py").write_text("a = 1\nb = 2\n")
    (tmp_path / "gone.py").write_text("x")
    before = checklib.snapshot(tmp_path)
    texts = evidence.read_texts(tmp_path, before)
    (tmp_path / "old.py").write_text("a = 1\nb = 333\n")
    (tmp_path / "gone.py").unlink()
    (tmp_path / "new.py").write_text("print('hi')\n")
    (tmp_path / ".env").write_text("TOKEN=hunter2")
    (tmp_path / "pic.bin").write_bytes(b"\0\1\2")
    (tmp_path / "big.txt").write_text("z" * 50_000)
    ev = evidence.collect(tmp_path, before, checklib.snapshot(tmp_path), texts)
    assert ev["added"] == [".env", "big.txt", "new.py", "pic.bin"]
    assert ev["modified"] == ["old.py"] and ev["deleted"] == ["gone.py"]
    assert "-b = 2" in ev["text"] and "+b = 333" in ev["text"] and "print('hi')" in ev["text"]
    assert "hunter2" not in ev["text"] and "added: .env" in ev["text"]  # named, never shown
    assert len(ev["text"]) < evidence.TOTAL + 2000


def test_verify_failure_goes_back_to_executor_without_claude(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [{"app.py": "import nope_missing"}, {"app.py": "x = 1  # fixed"}])
    task_id, res = asyncio.run(h.run_task("write app.py", str(ws), verify=OK_CMD))
    assert res.passed
    assert ex.calls[1][0] == "follow_up" and "nope_missing" in ex.calls[1][1]
    assert phases(store, task_id).count("check") == 1
    assert "exit code 0" in orch.evidence[0]


def test_verify_can_overrule_claude(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [{}] * 3)
    _, res = asyncio.run(h.run_task("write app.py", str(ws), verify=OK_CMD))
    assert not res.passed and orch.evidence == []  # Claude would have said yes


def test_hung_command_is_stopped_with_its_children(tmp_path):
    t = time.time()
    code, out = asyncio.run(evidence.run_command('{python} -c "import time; time.sleep(30)" && echo x', tmp_path, 1))
    assert code is None and "timed out" in out and time.time() - t < 10


# --- failures: replan and repair ---------------------------------------------------
def test_failed_subgoal_is_replaced(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [], [False, True, True], max_attempts=1)
    orch.replans = [Replan(action="replace", reason="smaller", subgoals=["part A1", "part B"])]

    async def compose(goal, children):
        return Composition(passed=children[-1][2], result="ok", gaps="")
    orch.compose = compose
    task_id, res = asyncio.run(h.run_task("SPLIT x", str(ws)))
    assert res.passed
    assert [n["goal"] for n in store.nodes(task_id)] == ["SPLIT x", "part A", "part A1", "part B"]
    assert "part A" in orch.problems[0]


def test_stop_skips_the_rest(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [], [False], max_attempts=1)
    orch.replans = [Replan(action="stop", reason="no database", subgoals=[])]
    task_id, res = asyncio.run(h.run_task("SPLIT x", str(ws)))
    assert not res.passed and len(ex.calls) == 1


def test_replans_are_limited(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [], [False] * 50, max_attempts=1, max_replans=2)
    orch.replans = [Replan(action="replace", reason="again", subgoals=["p", "q"]) for _ in range(50)]
    task_id, res = asyncio.run(h.run_task("SPLIT x", str(ws)))
    assert not res.passed and len(ex.calls) == 3  # part A, then one try per new plan, then a forced stop


def test_final_verify_failure_on_a_split_task_is_repaired(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [{"app.py": "import nope_missing"}, {}, {"app.py": "x = 1"}])
    task_id, res = asyncio.run(h.run_task("SPLIT x", str(ws), verify=OK_CMD))
    assert res.passed and store.task(task_id)["status"] == "succeeded"
    assert "nope_missing" in ex.calls[2][1]
    assert [n["kind"] for n in store.nodes(task_id)] == ["split", "atomic", "atomic", "repair"]


# --- pause and resume -----------------------------------------------------------
def test_transient_claude_error_is_retried_and_usage_limit_is_not(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [])
    real, errors = orch.check, ["timeout", "bad json"]

    async def flaky(*a, **k):
        if errors:
            raise RuntimeError(errors.pop(0))
        return await real(*a, **k)
    orch.check = flaky
    task_id, res = asyncio.run(h.run_task("x"))
    assert res.passed and len(ex.calls) == 1 and phases(store, task_id).count("retry") == 2

    errors[:] = ["Claude usage limit reached"]
    with pytest.raises(RuntimeError):
        asyncio.run(h.run_task("y"))
    task = store.tasks()[0]
    assert task["status"] == "paused" and "harness resume" in task["result"]
    assert "retry" not in phases(store, task["id"])


def test_executor_errors_pause_instead_of_burning_the_plan(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, ["bridge died", "bridge died", {"app.py": "x"}, {}])
    with pytest.raises(RuntimeError, match="Antigravity failed 2 times"):
        asyncio.run(h.run_task("SPLIT x", str(ws)))
    assert len(ex.calls) == 2 and orch.evidence == []
    _, res = asyncio.run(h.resume_task(store.tasks()[0]["id"]))
    assert res.passed and "look at what is there first" in ex.calls[2][1]


class Stop(BaseException):
    """Stands in for the process dying."""


class Counter:
    """Dies on the nth call to Claude or the executor, before (or, for the executor, after) it takes effect."""

    def __init__(self, at, after=False):
        self.n, self.at, self.after = 0, at, after

    def wrap(self, fn, executor=False):
        async def go(*a, **k):
            self.n += 1
            hit = self.n == self.at
            if hit and not (executor and self.after):
                raise Stop()
            out = await fn(*a, **k)
            if hit:
                raise Stop()
            return out
        return go


class Brain(ScriptedOrchestrator):
    """Decides from its inputs only, so a resumed run must reach the same end as an unbroken one."""

    def __init__(self):
        super().__init__([])

    async def propose(self, goal, context, depth, *a, **k):
        if goal in ("ROOT", "part B"):
            return Proposal(approach="split", kind="split", instructions="", success_criteria=[],
                            subgoals=["part A", "part B", "part C"] if goal == "ROOT" else ["b1", "b2"])
        return Proposal(approach="do", kind="atomic", instructions=f"do {goal}", success_criteria=[], subgoals=[])

    async def check(self, goal, proposal, output, evidence=""):
        ok = goal != "b1" and "first try" not in output
        return Check(passed=ok, summary=f"{goal}: {output}", feedback="" if ok else f"fix {goal}")

    async def replan(self, goal, approach, children, problem, remaining, max_subtasks, can_replace):
        if "parent goal is not met" in problem:
            return Replan(action="replace", reason="gap", subgoals=["part D"])
        return Replan(action="replace", reason="smaller", subgoals=["b1-small", "b2"])

    async def compose(self, goal, children):
        names = [g for g, _, _ in children]
        return Composition(passed=goal != "ROOT" or "part D" in names, result=" + ".join(names), gaps="need D")


class Hands:
    def __init__(self, ws):
        self.ws, self.log = ws, []

    async def run(self, prompt, cwd):
        self.log.append(prompt.split("\n")[0])
        name = prompt.split("\n")[0].removeprefix("do ")
        (self.ws / (name.replace(" ", "_")[:20] + ".txt")).write_text(prompt)
        if "Final checks" in prompt:
            (self.ws / "app.py").write_text("x = 1")
        return ExecResult("first try" if name == "part C" and "look at what" not in prompt else "done", "s")

    async def follow_up(self, session_id, question, cwd):
        self.log.append("follow " + question.split("\n")[0])
        return ExecResult("done", session_id)


def play(tmp_path, at, after=False):
    ws = tmp_path / f"ws{at}{after}"
    ws.mkdir()
    s = Settings(db_path=tmp_path / f"{at}{after}.db", retry_delay=0, max_attempts=2, learn=False)
    store, hands, counter = Store(s.db_path), Hands(ws), Counter(at, after)

    def team():
        o, e = Brain(), Hands(ws)
        e.log = hands.log
        for m in ("propose", "check", "replan", "compose"):
            setattr(o, m, counter.wrap(getattr(o, m)))
        for m in ("run", "follow_up"):
            setattr(e, m, counter.wrap(getattr(e, m), executor=True))
        return Harness(s, store, o, e)  # a new process each time
    try:
        tid, res = asyncio.run(team().run_task("ROOT", str(ws), verify=OK_CMD))
        crashed = False
    except Stop:
        crashed = True
        tid = store.tasks()[0]["id"]
        assert store.task(tid)["status"] == "paused"
        _, res = asyncio.run(team().resume_task(tid))
    tree = [(n["depth"], n["kind"], n["goal"], n["status"]) for n in store.nodes(tid)]
    left = store.conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    return crashed, res.passed, res.result, tree, hands.log, left, counter.n


@pytest.mark.parametrize("after", [False, True], ids=["before-effect", "after-effect"])
def test_resume_after_dying_at_any_call_reaches_the_same_end(tmp_path, after, monkeypatch):
    async def quick(command, cwd, timeout):  # stands in for OK_CMD; a real process ~600 times over is slow
        return (0, "") if Path(cwd, "app.py").exists() else (1, "no app.py")
    monkeypatch.setattr(evidence, "run_command", quick)
    crashed, passed, result, tree, log, left, calls = play(tmp_path, 0)
    assert passed and not crashed and calls > 20
    assert {k for _, k, _, _ in tree} == {"split", "atomic", "repair"}
    for at in range(1, calls + 1):
        crashed, *got, log2, left, n = play(tmp_path, at, after)
        assert crashed and got == [passed, result, tree], f"died at call {at}"
        assert left == 0
        # only the interrupted call is repeated (redoing a lost first try may save its follow-up)
        assert calls - 1 <= n <= calls + 1, f"died at call {at}: {n} calls vs {calls}"
        assert len(log2) <= len(log) + 1


def test_only_paused_tasks_resume_and_only_once(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [])
    tid, _ = asyncio.run(h.run_task("x"))
    with pytest.raises(CannotResume, match="succeeded"):
        asyncio.run(h.resume_task(tid))
    stuck = store.create_task("y", None)
    with pytest.raises(CannotResume, match="--force"):
        asyncio.run(h.resume_task(stuck))
    assert asyncio.run(h.resume_task(stuck, force=True))[1].passed
    lost = store.create_task("z", str(tmp_path / "missing"))
    with pytest.raises(CannotResume, match="folder is gone"):
        asyncio.run(h.resume_task(lost, force=True))


def test_old_database_is_upgraded(tmp_path):
    db = sqlite3.connect(tmp_path / "old.db")
    db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, goal TEXT NOT NULL, cwd TEXT, status TEXT NOT NULL,"
               " result TEXT, created_at REAL NOT NULL, finished_at REAL)")
    db.execute("INSERT INTO tasks VALUES ('a', 'g', NULL, 'succeeded', 'r', 1, 2)")
    db.commit()
    db.close()
    store = Store(tmp_path / "old.db")
    assert store.task("a")["options"] == {} and store.tasks()[0]["goal"] == "g"
    assert Store(tmp_path / "old.db").task("a")


def test_dashboard_pause_and_resume(tmp_path):
    s = Settings(db_path=tmp_path / "h.db", retry_delay=0)
    broken = [True]

    class Orch(ScriptedOrchestrator):
        async def check(self, *a, **k):
            if broken[0]:
                raise RuntimeError("usage limit reached")
            return await super().check(*a, **k)

    with TestClient(create_app(s, Store(s.db_path), orchestrator_factory=lambda: Orch([]))) as c:
        assert c.post("/api/tasks", json={"goal": "x", "mock": True, "verify": "true"}).status_code == 400
        tid = c.post("/api/tasks", json={"goal": "x", "mock": True}).json()["task_id"]

        def wait(status):
            end = time.time() + 5
            while (t := c.get(f"/api/tasks/{tid}").json()["task"])["status"] != status:
                assert time.time() < end, t
                time.sleep(0.02)
        wait("paused")
        assert c.post(f"/api/tasks/{tid}/resume", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
        broken[0] = False
        assert c.post(f"/api/tasks/{tid}/resume", json={}).status_code == 202
        wait("succeeded")
        assert c.post(f"/api/tasks/{tid}/resume", json={}).status_code == 409


def test_cli_takes_over_a_task_whose_process_was_killed(tmp_path):
    """The real thing: a separate `harness run` process, killed without warning, then `harness resume`."""
    import os
    import subprocess
    import sys

    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "goal.txt").write_text("寫一個程式\n第二行", encoding="utf-8")
    slow = tmp_path / "slow_claude.py"
    fake = tmp_path / "fast_claude.py"  # plans one atomic step, then passes it
    fake.write_text("import json, sys\n"
                    "out = ({'approach': 'a', 'kind': 'atomic', 'instructions': 'do it', 'success_criteria': [], 'subgoals': []}\n"
                    "       if 'subgoals' in str(sys.argv) else {'passed': True, 'summary': 'fine', 'feedback': ''})\n"
                    "print(json.dumps({'subtype': 'success', 'structured_output': out}))\n")
    slow.write_text("import time; time.sleep(60)")
    env = {**os.environ, "HARNESS_DB": str(tmp_path / "h.db"), "HARNESS_LEARN": "false",
           "HARNESS_CONFIG": str(tmp_path / "none.toml"), "PYTHONIOENCODING": "utf-8"}

    def cli(claude, *args):
        (tmp_path / "harness.toml").write_text(f"claude_command = [{sys.executable!r}, {str(claude)!r}]\n", encoding="utf-8")
        return [sys.executable, "-m", "harness.cli", *args], {**env, "HARNESS_CONFIG": str(tmp_path / "harness.toml")}

    cmd, e = cli(slow, "run", "--goal-file", str(tmp_path / "goal.txt"), "--cwd", str(ws), "--mock")
    p = subprocess.Popen(cmd, env=e, stdout=subprocess.DEVNULL, start_new_session=True)
    store, end = Store(tmp_path / "h.db"), time.time() + 20
    while not (store.tasks() and store.nodes(store.tasks()[0]["id"])):
        assert time.time() < end
        time.sleep(0.05)
    tid = store.tasks()[0]["id"]
    cmd, e = cli(fake, "resume", tid)
    r = subprocess.run(cmd, env=e, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 1 and "--force" in r.stderr  # still running: not taken over by accident
    p.kill()
    p.wait()
    assert store.task(tid)["status"] == "running" and store.task(tid)["goal"] == "寫一個程式\n第二行"

    cmd, e = cli(fake, "resume", tid)
    r = subprocess.run(cmd, env=e, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "PASSED" in r.stdout, r.stderr
    assert store.task(tid)["status"] == "succeeded" and "resume" in phases(store, tid)


def test_ledger_grader_gives_an_empty_folder_nothing(tmp_path):
    import json
    import subprocess
    import sys

    grade = Path(__file__).parents[1] / "benchmarks" / "ledger" / "grade.py"
    r = subprocess.run([sys.executable, str(grade), str(tmp_path), "--json"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 1
    got = json.loads(r.stdout)
    assert (got["passed"], got["total"]) == (0, 36)
