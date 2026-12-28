"""A task paused by a Claude usage limit carries on by itself when the limit is over."""

import sqlite3
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import harness.server as srv
from harness.config import Settings
from harness.limits import resume_at
from harness.loop import pause
from harness.store import Store
from test_loop import ScriptedOrchestrator
from test_stop import until

NOW = datetime(2026, 12, 28, 23, 30)  # a Monday


@pytest.mark.parametrize("text,want", [
    ("You've hit your session limit · resets 3:45pm", (2026, 12, 29, 15, 47)),
    ("You've hit your 5-hour limit · resets 11:45pm", (2026, 12, 28, 23, 47)),
    ("You've hit your session limit · resets 2am", (2026, 12, 29, 2, 2)),
    ("You've hit your weekly limit · resets Mon 12:00am", (2027, 1, 4, 0, 2)),
    ("You've hit your weekly limit · resets Thu 9:00am", (2026, 12, 31, 9, 2)),
    ("You've hit your weekly limit · resets Jan 2, 12pm", (2027, 1, 2, 12, 2)),
    ("Claude usage limit reached. Your limit will reset at 3am", (2026, 12, 29, 3, 2)),
    ("You've hit your session limit · resets 11:29pm", (2026, 12, 28, 23, 40)),  # just over, still refused
    ("Claude usage limit reached", None),
    ("You've hit your monthly spend limit", None),
    ("The build resets at 3pm", None),
    ("limit · resets 25:00pm", None),
    ("limit · resets Feb 31, 3pm", None),
])
def test_reading_the_reset_time(text, want):
    got = resume_at(text, NOW.timestamp())
    assert (got and datetime.fromtimestamp(got)) == (want and datetime(*want))


def test_time_zone_in_the_message():
    noon_utc = datetime.fromisoformat("2026-12-28T12:00:00+00:00").timestamp()
    got = resume_at("You've hit your session limit · resets 9pm (Asia/Taipei)", noon_utc)  # it is 8pm there
    assert got == datetime.fromisoformat("2026-12-28T13:02:00+00:00").timestamp()


class Limited(ScriptedOrchestrator):
    hit = True

    async def check(self, *a, **k):
        if Limited.hit:
            Limited.hit = False
            raise RuntimeError("You've hit your session limit · resets 3:45pm")
        return await super().check(*a, **k)


def start(tmp_path, monkeypatch, **kw):
    Limited.hit = True
    monkeypatch.setattr(srv, "RESUME_POLL", 0.05)
    s = Settings(db_path=tmp_path / "h.db", **kw)
    store = Store(s.db_path)
    return TestClient(srv.create_app(s, store, lambda: Limited([True]))), store


def limited_task(c):
    tid = c.post("/api/tasks", json={"goal": "x", "mock": True}).json()["task_id"]
    get = lambda: c.get(f"/api/tasks/{tid}").json()["task"]  # noqa: E731
    until(lambda: get()["status"] == "paused")
    return tid, get


def test_carries_on_when_the_limit_is_over(tmp_path, monkeypatch):
    client, store = start(tmp_path, monkeypatch)
    with client as c:
        tid, get = limited_task(c)
        assert get()["resume_at"] > time.time()
        time.sleep(0.2)
        assert get()["status"] == "paused"  # not before its time
        c.portal.call(lambda: store.set_resume_at(tid, time.time() - 1))
        until(lambda: get()["status"] == "succeeded")
        assert get()["resume_at"] is None
        phases = [e["phase"] for e in c.get(f"/api/tasks/{tid}").json()["events"]]
        assert phases.count("probe_send") == 1  # the finished run was kept


def test_stay_paused(tmp_path, monkeypatch):
    client, _ = start(tmp_path, monkeypatch)
    with client as c:
        tid, get = limited_task(c)
        assert c.post(f"/api/tasks/{tid}/stay-paused", json={}).status_code == 200
        assert get()["resume_at"] is None and get()["status"] == "paused"


def test_can_be_turned_off(tmp_path, monkeypatch):
    client, store = start(tmp_path, monkeypatch, auto_resume=False)
    with client as c:
        tid, get = limited_task(c)
        assert c.get("/api/config").json()["auto_resume"] is False
        c.portal.call(lambda: store.set_resume_at(tid, time.time() - 1))
        time.sleep(0.3)
        assert get()["status"] == "paused"


def test_only_limits_and_not_practice(tmp_path):
    store = Store(tmp_path / "h.db")
    limit = RuntimeError("You've hit your session limit · resets 3:45pm")
    for goal, error in (("x", RuntimeError("Antigravity failed")), ("[practice: a] x", limit), ("x", KeyboardInterrupt())):
        tid = store.create_task(goal, None)
        pause(store, tid, error)
        assert store.task(tid)["resume_at"] is None


def test_a_missing_folder_is_not_tried_forever(tmp_path, monkeypatch):
    client, store = start(tmp_path, monkeypatch)
    tid = store.create_task("x", str(tmp_path / "gone"), {"mock": True})
    pause(store, tid, RuntimeError("limit · resets 3pm"))
    store.set_resume_at(tid, time.time() - 1)
    with client as c:
        until(lambda: c.get(f"/api/tasks/{tid}").json()["task"]["resume_at"] is None)
        assert c.get(f"/api/tasks/{tid}").json()["task"]["status"] == "paused"


def test_a_hiccup_does_not_end_the_watch(tmp_path, monkeypatch):
    client, store = start(tmp_path, monkeypatch)
    real, fails = store.due, [sqlite3.OperationalError("database is locked")]
    monkeypatch.setattr(store, "due", lambda now: (_ for _ in ()).throw(fails.pop()) if fails else real(now))
    with client as c:
        tid, get = limited_task(c)
        c.portal.call(lambda: store.set_resume_at(tid, time.time() - 1))
        until(lambda: get()["status"] == "succeeded")
    assert not fails
