"""A task paused by a Claude usage limit carries on by itself when the limit is over."""

import asyncio
import sqlite3
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import harness.server as srv
from harness import practice
from harness.config import Settings
from harness.executor import MockExecutor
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


def start(tmp_path, monkeypatch):
    Limited.hit = True
    monkeypatch.setattr(srv, "RESUME_POLL", 0.05)
    s = Settings(db_path=tmp_path / "h.db")
    store = Store(s.db_path)
    return TestClient(srv.create_app(s, store, lambda: Limited([True]))), store


def limited_task(c, auto=True):
    tid = c.post("/api/tasks", json={"goal": "x", "mock": True, "auto_resume": auto}).json()["task_id"]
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


def test_it_is_the_users_choice(tmp_path, monkeypatch):
    client, _ = start(tmp_path, monkeypatch)
    with client as c:
        tid, get = limited_task(c, auto=False)
        assert get()["resume_at"] is None  # not unless asked for
        choose = lambda on: c.post(f"/api/tasks/{tid}/auto-resume", json={"on": on})  # noqa: E731
        assert choose(True).json()["resume_at"] > time.time() and get()["options"]["auto_resume"] is True
        assert choose(False).json()["resume_at"] is None and get()["options"]["auto_resume"] is False
        assert get()["status"] == "paused"
        c.post(f"/api/tasks/{tid}/resume", json={})
        until(lambda: get()["status"] == "succeeded")
        assert choose(True).status_code == 409


def test_only_limits_and_not_practice(tmp_path):
    store = Store(tmp_path / "h.db")
    limit = RuntimeError("You've hit your session limit · resets 3:45pm")
    for goal, error in (("x", RuntimeError("Antigravity failed")), ("[practice: a] x", limit), ("x", KeyboardInterrupt())):
        tid = store.create_task(goal, None, {"auto_resume": True})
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


def test_stopped_by_hand_after_resuming_stays_stopped(tmp_path):
    store = Store(tmp_path / "h.db")
    tid = store.create_task("x", None, {"auto_resume": True})
    pause(store, tid, RuntimeError("limit · resets 3pm"))
    assert store.task(tid)["resume_at"]
    store.claim_paused(tid)
    pause(store, tid, KeyboardInterrupt())
    assert store.task(tid)["resume_at"] is None


def test_a_limit_ends_a_practice_round_instead_of_failing_the_rest(tmp_path):
    s = Settings(db_path=tmp_path / "h.db", workspace_root=tmp_path / "ws")
    store = Store(s.db_path)
    tasks = practice.load_suite()

    async def go():
        async with MockExecutor() as ex:
            await practice.run_round(s, store, lambda: Limited([True] * 9), ex, tasks)

    Limited.hit = True
    with pytest.raises(RuntimeError, match="session limit"):
        asyncio.run(go())
    card = practice.scorecard(store)
    assert [r["status"] for r in card["rounds"]] == ["stopped"] and card["rounds"][0]["n"] == 0
    asyncio.run(go())
    card = practice.scorecard(store)
    assert card["rounds"][-1]["status"] == "finished" and card["rounds"][-1]["n"] == len(tasks)
