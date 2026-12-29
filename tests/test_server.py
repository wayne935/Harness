import time

import pytest
from fastapi.testclient import TestClient

from harness.config import Settings
from harness.server import create_app
from harness.store import Store
from test_loop import ScriptedOrchestrator


@pytest.fixture
def client(tmp_path):
    s = Settings(db_path=tmp_path / "h.db", workspace_root=tmp_path / "ws")
    app = create_app(s, Store(s.db_path), orchestrator_factory=lambda: ScriptedOrchestrator([False, True, True]))
    with TestClient(app) as c:
        yield c


def wait_done(client, task_id, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        d = client.get(f"/api/tasks/{task_id}").json()
        # learning (reflect -> update) runs just after the task is marked finished
        if d["task"]["status"] != "running" and d["events"] and d["events"][-1]["phase"] == "update":
            return d
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def test_index_and_config(client):
    page = client.get("/").text
    for name, kind in (("style.css", "text/css"), ("app.js", "text/javascript"), ("zh.js", "text/javascript")):
        assert f"/static/{name}" in page
        r = client.get(f"/static/{name}")
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind)
        assert r.headers["cache-control"] == "no-cache"
    assert client.get("/static/index.html").status_code == 404
    cfg = client.get("/api/config").json()
    assert cfg["agy_configured"] is False


def test_start_mock_task_and_read_it_back(client):
    r = client.post("/api/tasks", json={"goal": "SPLIT build app", "mock": True})
    assert r.status_code == 202
    task_id = r.json()["task_id"]

    d = wait_done(client, task_id)
    assert d["task"]["status"] == "succeeded"
    assert [n["kind"] for n in d["nodes"]] == ["split", "atomic", "atomic"]
    phases = [e["phase"] for e in d["events"]]
    assert phases[0] == "task_start" and phases[-3:] == ["task_end", "reflect", "update"]
    assert phases.count("check") == 3  # first leaf failed once, then passed

    # incremental fetch returns only newer events
    last = d["events"][-2]["id"]
    assert [e["phase"] for e in client.get(f"/api/tasks/{task_id}?after={last}").json()["events"]] == ["update"]

    listed = client.get("/api/tasks").json()
    assert listed[0]["id"] == task_id and listed[0]["probe_count"] == 3


def test_real_executor_needs_agy_command(client):
    r = client.post("/api/tasks", json={"goal": "x", "mock": False})
    assert r.status_code == 400
    assert "AGY_BRIDGE_COMMAND" in r.json()["detail"]


def test_refuses_cross_site_and_non_local_requests(client):
    body = {"goal": "x", "mock": True}
    assert client.post("/api/tasks", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/tasks", json=body, headers={"Host": "evil.example:8765"}).status_code == 403
    r = client.post("/api/tasks", content='{"goal":"x","mock":true}', headers={"Content-Type": "text/plain"})
    assert r.status_code in (415, 422)


def test_unknown_task_404(client):
    assert client.get("/api/tasks/nope").status_code == 404


def test_lessons_api_list_and_curate(client):
    store = client.app.state.store
    lid = store.add_lesson("Show test output", "python tests", None)
    got = client.get("/api/lessons").json()
    assert got[0]["id"] == lid and got[0]["win_rate"] == 0.5 and got[0]["history"][0]["action"] == "add"

    assert client.post(f"/api/lessons/{lid}/retire", json={}).json()["status"] == "retired"
    assert client.post(f"/api/lessons/{lid}/restore", json={}).json()["status"] == "active"
    assert client.post(f"/api/lessons/{lid}/delete", json={}).status_code == 404
    assert client.post(f"/api/lessons/{lid}/retire", json={}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_practice_round_from_dashboard(client, tmp_path, monkeypatch):
    import harness.server as srv
    monkeypatch.setattr(client.app.state, "round_task", None)
    r = client.post("/api/practice", json={"mock": True, "only": ["fizzbuzz"]})
    assert r.status_code == 202, r.text
    assert client.post("/api/practice", json={"mock": True}).status_code in (202, 409)
    deadline = time.time() + 30
    while time.time() < deadline:
        card = client.get("/api/scorecard").json()
        if card["rounds"] and card["rounds"][0]["status"] == "finished":
            break
        time.sleep(0.1)
    rnd = card["rounds"][0]
    assert rnd["n"] == 1 and rnd["passed"] == 0  # mock executor writes nothing, so the grader fails it
    assert {t["id"] for t in card["suite"]} >= {"fizzbuzz", "fix-median"}
    assert client.post("/api/practice", json={"mock": True, "only": ["nope"]}).status_code in (400, 409)
