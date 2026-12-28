"""Stopping a task from the dashboard: it ends promptly, cleans up, and can be resumed."""

import asyncio
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

import harness.server as srv
from harness.config import Settings
from harness.executor import MockExecutor
from harness.orchestrator import Check, ClaudeCodeOrchestrator
from harness.store import Store
from test_loop import ScriptedOrchestrator

LOCAL = {"json": {}}


class SlowExecutor(MockExecutor):
    slow = True
    closed = 0

    async def __aexit__(self, *exc):
        SlowExecutor.closed += 1

    async def run(self, prompt, cwd):
        if SlowExecutor.slow:
            await asyncio.sleep(60)
        return await super().run(prompt, cwd)


@pytest.fixture
def client(tmp_path, monkeypatch):
    SlowExecutor.slow, SlowExecutor.closed = True, 0
    monkeypatch.setattr(srv, "MockExecutor", SlowExecutor)
    s = Settings(db_path=tmp_path / "h.db", workspace_root=tmp_path / "ws")
    with TestClient(srv.create_app(s, Store(s.db_path), lambda: ScriptedOrchestrator([True]))) as c:
        yield c


def until(check, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        got = check()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


def phases(client, tid):
    return [e["phase"] for e in client.get(f"/api/tasks/{tid}").json()["events"]]


def test_stop_pauses_and_resume_finishes(client):
    tid = client.post("/api/tasks", json={"goal": "x", "mock": True}).json()["task_id"]
    until(lambda: "probe_send" in phases(client, tid))
    r = client.post(f"/api/tasks/{tid}/stop", **LOCAL)
    assert r.status_code == 200 and r.json()["status"] == "paused"
    assert SlowExecutor.closed == 1 and not client.app.state.running
    assert client.post(f"/api/tasks/{tid}/stop", **LOCAL).status_code == 409  # already stopped

    SlowExecutor.slow = False
    assert client.post(f"/api/tasks/{tid}/resume", **LOCAL).status_code == 202
    until(lambda: client.get(f"/api/tasks/{tid}").json()["task"]["status"] == "succeeded")
    assert phases(client, tid).count("propose") == 1  # the plan was kept


def test_stop_refuses_what_it_cannot_stop(client):
    assert client.post("/api/tasks/nope/stop", **LOCAL).status_code == 404
    elsewhere = client.app.state.store.create_task("started with harness run", None)
    r = client.post(f"/api/tasks/{elsewhere}/stop", **LOCAL)
    assert r.status_code == 409 and "another window" in r.json()["detail"]
    assert client.app.state.store.task(elsewhere)["status"] == "running"
    r = client.post(f"/api/tasks/{elsewhere}/stop", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_stopping_before_the_task_began_still_pauses_it(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "MockExecutor", SlowExecutor)
    s = Settings(db_path=tmp_path / "h.db")
    app = srv.create_app(s, Store(s.db_path), lambda: ScriptedOrchestrator([True]))
    route = {r.path: r.endpoint for r in app.routes if getattr(r, "methods", None) == {"POST"}}

    class Request:
        headers = {"host": "localhost:1", "content-type": "application/json"}

    async def go():
        tid = (await route["/api/tasks"](srv.NewTask(goal="x", mock=True), Request()))["task_id"]
        return await route["/api/tasks/{task_id}/stop"](tid, Request())  # no await in between: run() never started

    assert asyncio.run(go())["status"] == "paused"


def test_stop_a_practice_round(client):
    client.post("/api/practice", json={"mock": True, "only": ["fizzbuzz"]})
    task = until(lambda: client.get("/api/tasks").json())[0]
    r = client.post(f"/api/tasks/{task['id']}/stop", **LOCAL)
    assert r.status_code == 409 and "practice round" in r.json()["detail"]
    assert client.post("/api/practice/stop", **LOCAL).status_code == 200
    card = client.get("/api/scorecard").json()
    assert card["running"] is False and card["rounds"][0]["status"] == "finished"
    assert client.get(f"/api/tasks/{task['id']}").json()["task"]["status"] == "paused"
    assert client.post("/api/practice/stop", **LOCAL).status_code == 409


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX process check")
@pytest.mark.parametrize("how", ["stopped", "timed out"])
def test_claude_and_its_children_end_with_the_task(tmp_path, how):
    """`claude` may be a launcher script; the process it starts must not be left behind."""
    pidfile = tmp_path / "pid"
    child = f"import os,time; open({str(pidfile)!r},'w').write(str(os.getpid())); time.sleep(60)"
    launcher = tmp_path / "launcher.py"
    launcher.write_text(f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])", encoding="utf-8")
    s = Settings(claude_command=[sys.executable, str(launcher)], claude_timeout=60 if how == "stopped" else 2)

    async def go():
        t = asyncio.create_task(ClaudeCodeOrchestrator(s)._ask("hi", Check))
        while not (pidfile.exists() and pidfile.read_text()):
            await asyncio.sleep(0.05)
        if how == "stopped":
            t.cancel()
        await asyncio.gather(t, return_exceptions=True)

    asyncio.run(go())
    pid = int(pidfile.read_text())

    def gone():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:  # killed but not reaped yet counts as gone
            return open(f"/proc/{pid}/stat").read().split(") ")[1][0] == "Z"
        except OSError:
            return True

    until(gone)
