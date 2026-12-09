import asyncio

from harness.config import Settings
from harness.executor import MockExecutor
from harness.learning import apply_updates, recall, score_recalled, tokens, win_rate
from harness.loop import Harness
from harness.orchestrator import LessonOp
from harness.store import Store
from test_loop import ScriptedOrchestrator


def op(action, lesson_id="", text="", applies_when="", reason="r"):
    return LessonOp(action=action, lesson_id=lesson_id, text=text, applies_when=applies_when, reason=reason)


def harness(tmp_path, checks, reflections=None, **kw):
    s = Settings(db_path=tmp_path / "h.db", **kw)
    store = Store(s.db_path)
    orch = ScriptedOrchestrator(checks, reflections)
    return Harness(s, store, orch, MockExecutor()), store, orch


def test_reflection_adds_lessons_and_next_task_recalls_them(tmp_path):
    h, store, orch = harness(tmp_path, [False, True, True], reflections=[
        [op("add", text="Ask the executor to show the pytest output", applies_when="python tests pytest")],
    ])
    t1, _ = asyncio.run(h.run_task("write python tests for parser"))
    lessons = store.lessons("active")
    assert [l["text"] for l in lessons] == ["Ask the executor to show the pytest output"]
    assert "CHECK #1: FAIL" in orch.reflect_inputs[0][0]  # trace includes the failed check

    t2, res = asyncio.run(h.run_task("add pytest tests for the python cli"))
    assert res.passed
    assert "show the pytest output" in orch.seen_lessons[-1]  # recalled into Propose
    assert store.task_lesson_ids(t2) == [lessons[0]["id"]]
    les = store.lesson(lessons[0]["id"])
    assert (les["uses"], les["wins"]) == (1, 1)
    phases = [e["phase"] for e in store.events(t2)]
    assert "recall" in phases and phases[-2:] == ["reflect", "update"]


def test_update_ops_reinforce_revise_retire_and_skip_unknown(tmp_path):
    store = Store(tmp_path / "h.db")
    a = store.add_lesson("A", "x", None)
    b = store.add_lesson("B", "y", None)
    c = store.add_lesson("C", "z", None)
    applied = apply_updates(store, "t1", [
        op("reinforce", a), op("revise", b, text="B2"), op("retire", c), op("retire", "nope"),
        op("add", text="D1"), op("add", text="D2"), op("add", text="D3"), op("add", text="D4"),
    ])
    assert store.lesson(a)["reinforced"] == 1
    assert store.lesson(b)["text"] == "B2" and store.lesson(b)["applies_when"] == "y"
    assert store.lesson(c)["status"] == "retired"
    assert len(applied["add"]) == 3 and len(applied["skipped"]) == 2  # unknown id + 4th add
    assert [h["action"] for h in store.lesson_history(b)] == ["add", "revise"]


def test_lessons_that_keep_failing_are_auto_retired(tmp_path):
    store = Store(tmp_path / "h.db")
    lid = store.add_lesson("bad advice", "anything", None)
    for i in range(4):
        store.record_lesson_use(f"t{i}", lid)
        retired = score_recalled(store, f"t{i}", succeeded=False)
    assert retired == [lid]
    les = store.lesson(lid)
    assert les["status"] == "retired" and les["uses"] == 4 and win_rate(les) < 0.3


def test_recall_ranks_by_relevance_when_playbook_is_large(tmp_path):
    store = Store(tmp_path / "h.db")
    for i in range(10):
        store.add_lesson(f"generic lesson {i}", "cooking recipes", None)
    hit = store.add_lesson("Pin dependency versions", "python packaging pip install", None)
    got = recall(store, "fix the pip install error in python project", limit=3)
    assert [g["id"] for g in got] == [hit]


def test_tokens_handle_chinese():
    assert "測試" in tokens("請寫測試") and "python" in tokens("Python 程式")


def test_learning_can_be_turned_off(tmp_path):
    h, store, orch = harness(tmp_path, [True], learn=False)
    t, _ = asyncio.run(h.run_task("anything"))
    assert orch.reflect_inputs == []
    assert "reflect" not in [e["phase"] for e in store.events(t)]


def test_learning_failure_does_not_fail_task(tmp_path):
    h, store, orch = harness(tmp_path, [True])

    async def boom(trace, lessons):
        raise RuntimeError("api down")

    orch.reflect = boom
    t, res = asyncio.run(h.run_task("anything"))
    assert res.passed and store.task(t)["status"] == "succeeded"
    assert store.events(t)[-1]["payload"]["error"].startswith("learning failed")
