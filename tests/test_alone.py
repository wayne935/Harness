"""A task given to Claude or Antigravity alone."""

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness.cli import main
from harness.config import Settings
from harness.executor import MockExecutor
from harness.server import create_app
from harness.store import Store

HERE = Path(__file__).parent
CHECK = f'"{sys.executable}" -c "import sys; sys.exit(open(\'done.txt\').read() != \'right\')"'


def no_claude():
    raise AssertionError("nobody should ask Claude to plan or check")


@pytest.fixture
def world(tmp_path, monkeypatch):
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_WORKER_LOG", str(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-be-used")
    s = Settings(db_path=tmp_path / "h.db", claude_command=[sys.executable, str(HERE / "fake_worker.py")], model="opus",
                 retry_delay=0)
    ws = tmp_path / "ws"
    ws.mkdir()
    store = Store(s.db_path)
    with TestClient(create_app(s, store, orchestrator_factory=no_claude)) as c:
        c.settings, c.store, c.ws = s, store, ws
        c.calls = lambda: [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        yield c


def run(c, goal, **body):
    r = c.post("/api/tasks", json={"goal": goal, "cwd": str(c.ws), **body})
    assert r.status_code == 202, r.text
    tid = r.json()["task_id"]
    end = time.time() + 20
    while tid in c.app.state.running:
        assert time.time() < end
        c.get("/api/config")
        time.sleep(0.02)
    d = c.get(f"/api/tasks/{tid}").json()
    return d["task"], d["events"]


def test_claude_alone_does_the_work_in_the_folder(world):
    task, events = run(world, "write done.txt", who="claude")
    assert task["status"] == "succeeded" and task["result"] == "did it"
    assert (world.ws / "done.txt").read_text() == "right"
    [call] = world.calls()
    assert Path(call["cwd"]).samefile(world.ws) and call["api_key"] is None
    assert call["args"][call["args"].index("--permission-mode") + 1] == "auto"
    assert "--dangerously-skip-permissions" not in call["args"]
    assert call["prompt"] == "write done.txt"  # the user's own words
    check = next(e for e in events if e["phase"] == "check")
    assert check["actor"] == "harness" and check["payload"]["unchecked"]
    assert next(e for e in events if e["phase"] == "evidence")["payload"]["added"] == ["done.txt"]
    assert not {"reflect", "update", "error"} & {e["phase"] for e in events}
    assert any(e["phase"] == "restore_point" and e["payload"]["ok"] for e in events)  # can be undone
    assert task["options"]["models"]["claude"] == "opus"


def test_a_failed_verify_command_goes_back_to_the_same_session(world):
    task, events = run(world, "SLIP", who="claude", verify=CHECK)
    assert task["status"] == "succeeded", task["result"]
    first, second = world.calls()
    assert "--resume" not in first["args"] and second["args"][second["args"].index("--resume") + 1] == "s-1"
    assert not next(e for e in events if e["phase"] == "check")["payload"]["unchecked"]


def test_a_usage_limit_pauses_and_can_carry_on_by_itself(world):
    task, events = run(world, "LIMIT", who="claude", auto_resume=True)
    assert task["status"] == "paused" and task["resume_at"]
    assert len(world.calls()) == 1  # trying again at once can't help
    assert "session limit" in events[-1]["payload"]["error"]


def test_other_errors_are_tried_again_then_pause(world):
    task, _ = run(world, "BROKEN", who="claude")
    assert task["status"] == "paused" and "Claude failed 2 times" in task["result"]


def test_antigravity_alone_never_asks_claude(world, monkeypatch):
    agy = MockExecutor(["All done.\n\n---\n[agy-bridge] model: X | session: s1 (use follow_up to continue)"])
    monkeypatch.setattr("harness.executor.AgyBridgeExecutor", lambda *a: agy)
    world.settings.agy_command = ["agy-bridge"]
    world.settings.claude_command = ["no-such-program"]
    world.store.add_lesson("Write tests first", "word counter", None, "x")
    task, events = run(world, "build a word counter", who="antigravity", questions="ask")
    assert task["status"] == "succeeded" and task["result"] == "All done."
    assert "Write tests first" in agy.calls[0][1]
    assert world.store.lessons()[0]["uses"] == 0  # nobody checked, so it counts neither way


def test_who_needs_what(world):
    c = world
    assert "Antigravity can't be reached" in c.post("/api/tasks", json={"goal": "x", "who": "antigravity"}).json()["detail"]
    assert c.post("/api/tasks", json={"goal": "x", "who": "somebody"}).status_code == 422
    c.settings.backend = "api"
    assert "alone through Claude Code" in c.post("/api/tasks", json={"goal": "x", "who": "claude"}).json()["detail"]


def test_from_the_command_line(world, tmp_path, monkeypatch, capsys):
    (tmp_path / "harness.toml").write_text(
        f"claude_command = [{sys.executable!r}, {str(HERE / 'fake_worker.py')!r}]\n", encoding="utf-8")
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "harness.toml"))
    monkeypatch.setenv("HARNESS_DB", str(tmp_path / "cli.db"))
    assert main(["run", "write it", "--cwd", str(world.ws), "--who", "claude"]) == 0
    assert "did it" in capsys.readouterr().out
    assert main(["run", "write it", "--who", "antigravity"]) == 1
    assert "Claude alone" in capsys.readouterr().err
