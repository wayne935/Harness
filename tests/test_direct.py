"""Small tasks go straight to Antigravity; Claude only steps in when needed."""

import asyncio
import sys
from pathlib import Path

import pytest

from harness import evidence
from harness.config import Settings
from harness.executor import ExecResult
from harness.loop import LONG_GOAL, Harness, pause
from harness.store import Store
from test_loop import ScriptedOrchestrator

VERIFY = f'"{sys.executable}" test_app.py'
TEST = "import pathlib, sys\nsys.exit(pathlib.Path('app.py').read_text() != 'right')\n"


class Worker:
    """Antigravity: each run writes the next set of files, or returns a ready result."""

    def __init__(self, ws, runs):
        self.ws, self.runs, self.calls = ws, list(runs), []

    async def _go(self, kind, prompt):
        self.calls.append((kind, prompt))
        step = self.runs.pop(0)
        if isinstance(step, ExecResult):
            return step
        for name, text in step.items():
            (self.ws / name).write_text(text, encoding="utf-8")
        return ExecResult("I did it", session_id="s1")

    async def run(self, prompt, cwd):
        return await self._go("run", prompt)

    async def follow_up(self, session_id, question, cwd):
        return await self._go("follow_up", question)


class World:
    def __init__(self, tmp_path, runs, checks=(), **kw):
        self.ws = tmp_path / "ws"
        self.ws.mkdir()
        (self.ws / "app.py").write_text("wrong")
        (self.ws / "test_app.py").write_text(TEST)
        self.settings = Settings(db_path=tmp_path / "h.db", retry_delay=0, claude_retries=0, **kw)
        self.store, self.claude = Store(self.settings.db_path), ScriptedOrchestrator(list(checks))
        self.agy = Worker(self.ws, runs)
        self.h = Harness(self.settings, self.store, self.claude, self.agy)

    def run(self, goal="fix app.py", who="auto", verify=VERIFY, **options):
        self.id = self.store.create_task(goal, str(self.ws), {"who": who, "verify": verify, **options})
        return asyncio.run(self.h.run_task(goal, str(self.ws), task_id=self.id))[1]

    def phases(self):
        return [e["phase"] for e in self.store.events(self.id)]

    def last(self, phase):
        return next(e["payload"] for e in reversed(self.store.events(self.id)) if e["phase"] == phase)

    @property
    def usage(self):
        return self.store.usage(self.id)

    @property
    def route(self):
        return self.store.task(self.id)["options"]["route"]


def test_a_small_task_that_proves_itself_uses_no_claude(tmp_path):
    w = World(tmp_path, [{"app.py": "right"}])
    res = w.run()
    assert res.passed and res.result == "I did it"
    assert w.agy.calls[0][1].startswith("fix app.py")  # the user's own words
    assert w.route == {"way": "direct", "why": "verify"}
    assert w.last("review") == {"attempt": 1, "needed": False, "why": "", "files": []}
    assert "claude" not in w.usage and not w.claude.proposed and not w.claude.reflect_inputs
    assert w.usage["antigravity"]["calls"] == 1 and w.usage["verify"]["calls"] == 2
    assert w.last("restore_point")["ok"]


@pytest.mark.parametrize("who, why", [("team", "chosen"), ("auto", "off")])
def test_the_full_way_can_be_chosen(tmp_path, who, why):
    w = World(tmp_path, [{"app.py": "right"}], direct_first=who != "auto")
    assert w.run(who=who).passed
    assert w.route == {"way": "full", "why": why}
    assert w.usage["claude"]["by"] == {"propose": 1, "check": 1, "reflect": 1}


def test_what_does_not_go_direct(tmp_path):
    w = World(tmp_path, [{"app.py": "right"}] * 3)
    w.run(verify="")
    assert w.route["why"] == "no_verify"
    w.run("字" * (LONG_GOAL // 2 + 1))
    assert w.route["why"] == "long"
    w.run(mock=True)
    assert w.route["why"] == "mock" and "antigravity" not in w.usage


def test_claude_takes_over_when_the_command_fails(tmp_path):
    w = World(tmp_path, [{"app.py": "still wrong"}, {"app.py": "right"}])
    assert w.run().passed
    assert w.last("takeover")["why"] == "verify" and w.last("takeover")["files"] == ["app.py"]
    _, context, ask = w.claude.proposed[0]
    assert "already tried this goal once" in context and "test_app.py" in context and "I did it" in context and not ask
    assert [k for k, _ in w.agy.calls] == ["run", "run"] and w.agy.calls[1][1].startswith("do fix app.py")
    assert "app.py" in w.claude.evidence[0]  # everything since the task began
    assert w.usage["claude"]["by"] == {"propose": 1, "check": 1, "reflect": 1}


def test_claude_may_split_what_was_too_much_for_one_run(tmp_path):
    w = World(tmp_path, [ExecResult("agy timed out after 1800s", is_error=True), {}, {"app.py": "right"}])
    assert w.run("SPLIT fix it").passed
    assert w.last("takeover")["why"] == "timeout" and "ran out of time" in w.claude.proposed[0][1]
    nodes = w.store.nodes(w.id)
    assert [n["kind"] for n in nodes] == ["split", "atomic", "atomic"]


def test_antigravity_does_not_mark_its_own_work(tmp_path):
    w = World(tmp_path, [{"test_app.py": "", "app.py": "still wrong"}, {"test_app.py": TEST, "app.py": "right"}], checks=[False, True])
    assert w.run().passed
    assert w.last("review")["why"] == "tests_changed" and w.last("review")["files"] == ["test_app.py"]
    assert "mark on its own work" in w.claude.evidence[0]
    assert w.agy.calls[1] == ("follow_up", "fix it")  # Claude's feedback, to the same session
    assert w.usage["claude"]["by"] == {"check": 2, "reflect": 1}


def test_a_command_that_passed_before_the_work_proves_little(tmp_path):
    w = World(tmp_path, [{"notes.md": "new"}])
    (w.ws / "app.py").write_text("right")
    assert w.run().passed
    assert w.last("precheck")["passed"] and w.last("review")["why"] == "passed_before"
    assert w.usage["claude"]["by"] == {"check": 1}  # right the first time: no reflection


def test_a_result_out_of_nowhere_is_checked(tmp_path):
    w = World(tmp_path, [{}])
    flaky = "import pathlib; p = pathlib.Path('__pycache__'); seen = p.exists(); p.mkdir(exist_ok=True); raise SystemExit(not seen)"
    assert w.run(verify=f'"{sys.executable}" -c "{flaky}"').passed
    assert w.last("review")["why"] == "nothing_changed"


def test_broken_rules_go_back_without_claude_until_the_tries_are_used_up(tmp_path):
    w = World(tmp_path, [{"app.py": "bad"}, {"app.py": "bad!"}, {"app.py": "right"}], max_attempts=2)
    w.store.add_check("forbid", {"pattern": "bad", "glob": ["*.py"], "examples": {}}, "No bad", "global", "", "probe")
    assert w.run().passed
    assert [k for k, _ in w.agy.calls] == ["run", "follow_up", "run"]
    assert w.last("takeover")["why"] == "checks"


def test_a_usage_limit_at_the_takeover_resumes_with_claudes_plan(tmp_path):
    w = World(tmp_path, [{"app.py": "still wrong"}, {"app.py": "right"}])
    plan = w.claude.propose

    async def limit(*a, **kw):
        raise RuntimeError("You've hit your session limit · resets 3:45pm")

    w.claude.propose = limit
    with pytest.raises(RuntimeError):
        w.run()
    assert w.store.task(w.id)["status"] == "paused"
    w.claude.propose = plan
    _, res = asyncio.run(w.h.resume_task(w.id))
    assert res.passed and len(w.agy.calls) == 2  # the direct attempt isn't done again
    assert w.phases().count("takeover") == 1 and "already tried" in w.claude.proposed[0][1]


def test_a_stop_during_the_direct_run_resumes_directly(tmp_path):
    w = World(tmp_path, [{"app.py": "right"}])
    go = w.agy._go

    async def stopped(kind, prompt):
        raise asyncio.CancelledError

    w.agy._go = stopped
    with pytest.raises(asyncio.CancelledError):
        w.run()
    w.agy._go = go
    _, res = asyncio.run(w.h.resume_task(w.id))
    assert res.passed and "claude" not in w.usage and w.phases().count("precheck") == 1


def test_a_task_from_before_keeps_its_way(tmp_path):
    w = World(tmp_path, [])
    w.id = w.store.create_task("old", str(w.ws), {"verify": VERIFY, "who": "auto"})
    w.store.create_node(w.id, None, 0, "old")
    pause(w.store, w.id, RuntimeError("x"))
    assert w.h._route(w.id, w.store.task(w.id)) == "full"


def test_which_files_decide_the_verdict():
    files = ["src/app.py", "tests/data/x.json", "test_a.py", "a_test.go", "web/a.spec.ts", "pyproject.toml", "latest.py",
             "contest.md", "check.py", "tools/run.py", "conftest.py"]
    assert evidence.judges(files, "python check.py && python -m tools.run") == [
        "tests/data/x.json", "test_a.py", "a_test.go", "web/a.spec.ts", "pyproject.toml", "check.py", "tools/run.py", "conftest.py"]


def test_the_dashboard_and_command_line_start_tasks_on_auto(tmp_path, monkeypatch, capsys):
    import time

    from fastapi.testclient import TestClient

    from harness import cli, server

    class Ready(Worker):
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): pass

    w = World(tmp_path, [], agy_command=["agy-bridge"])
    make = lambda s, o: Ready(w.ws, [{"app.py": "right"}])  # noqa: E731
    monkeypatch.setattr(server, "executor_for", make)
    with TestClient(server.create_app(w.settings, w.store, lambda: w.claude)) as c:
        tid = c.post("/api/tasks", json={"goal": "fix app.py", "cwd": str(w.ws), "verify": VERIFY}).json()["task_id"]
        end = time.time() + 20
        while (d := c.get(f"/api/tasks/{tid}").json())["task"]["status"] == "running":
            assert time.time() < end
            time.sleep(0.02)
    assert d["task"]["status"] == "succeeded" and d["task"]["options"]["route"]["way"] == "direct"
    assert d["usage"]["antigravity"]["calls"] == 1 and "claude" not in d["usage"]

    (w.ws / "app.py").write_text("wrong")
    monkeypatch.setattr(cli, "executor_for", make)
    monkeypatch.setattr(cli, "make_orchestrator", lambda s: w.claude)
    monkeypatch.setenv("AGY_BRIDGE_COMMAND", "agy-bridge")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["run", "fix app.py", "--cwd", str(w.ws), "--verify", VERIFY]) == 0
    assert "Used: Claude 0 calls (0s), Antigravity 1 run" in capsys.readouterr().out
