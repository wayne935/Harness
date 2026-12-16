"""Phase 2: Reflect promotes recurring lessons into automatic checks (and demotes bad ones)."""

import asyncio

from harness import checks as checklib
from harness.config import Settings
from harness.learning import apply_updates, format_lessons, score_recalled
from harness.loop import Harness
from harness.orchestrator import CheckProposal, LessonOp
from harness.store import Store
from test_checks import FileExecutor
from test_loop import ScriptedOrchestrator

BAD = "try:\n    run()\nexcept:\n    pass\n"
GOOD = "try:\n    run()\nexcept OSError:\n    pass\n"


def bare_except(**kw):
    d = dict(kind="forbid", message="Don't swallow errors with a bare except", pattern=r"^\s*except\s*:",
             glob=["*.py"], path="", contains=[], scope="global", applies_when="",
             bad_examples=["except:\n    pass"], good_examples=["except ValueError:"])
    d.update(kw)
    return CheckProposal(**d)


def promote(lesson_id, check=None, reason="same mistake again"):
    return LessonOp(action="promote", lesson_id=lesson_id, text="", applies_when="", reason=reason,
                    check=check or bare_except())


def op(action, lesson_id, reason="r"):
    return LessonOp(action=action, lesson_id=lesson_id, text="", applies_when="", reason=reason)


def lesson(store):
    return store.add_lesson("Never use a bare except; catch specific exceptions", "python error handling", None)


def test_no_promotion_without_evidence(tmp_path):
    store = Store(tmp_path / "h.db")
    lid = lesson(store)
    tid = store.create_task("write code", None)
    applied = apply_updates(store, tid, [promote(lid)], ctx={"passed": True})
    assert applied["promote"] == [] and "not enough evidence" in applied["skipped"][0]["why"]
    assert store.checks() == []


def test_promotion_after_reinforced_twice(tmp_path):
    store = Store(tmp_path / "h.db")
    lid = lesson(store)
    tid = store.create_task("write code", None)
    applied = apply_updates(store, tid, [op("reinforce", lid), op("reinforce", lid), promote(lid)], ctx={"passed": True})
    assert len(applied["promote"]) == 1
    c = store.check(applied["promote"][0])
    assert c["lesson_id"] == lid and c["status"] == "active" and c["stage"] == "probe"
    assert "promoted by reflection: reinforced 2 times" in store.check_history(c["id"])[0]["detail"]
    assert [h["action"] for h in store.lesson_history(lid)][-1] == "promote"
    assert "ENFORCED by check" in format_lessons([store.lesson(lid)], store.checks("active"))


def test_promotion_rejects_bad_specs(tmp_path):
    store = Store(tmp_path / "h.db")
    lid = lesson(store)
    store.update_lesson(lid, None, "reinforce", "", reinforced=2)
    tid = store.create_task("write code", None)
    cases = [
        (bare_except(good_examples=[]), "bad and one good"),
        (bare_except(bad_examples=["except ValueError:"]), "self-test failed"),
        (bare_except(scope="project"), "no working folder"),
    ]
    for check, why in cases:
        applied = apply_updates(store, tid, [promote(lid, check)], ctx={"passed": True, "cwd": None})
        assert applied["promote"] == [] and why in applied["skipped"][0]["why"], applied
    two = apply_updates(store, tid, [promote(lid), promote(lid)], ctx={"passed": True})
    assert len(two["promote"]) == 1 and two["skipped"][0]["why"] == "one promotion per task"
    again = apply_updates(store, tid, [promote(lid)], ctx={"passed": True})
    assert again["skipped"][0]["why"] == "lesson already has an active check"


def test_promotion_refused_if_it_would_fail_a_passing_task(tmp_path):
    store = Store(tmp_path / "h.db")
    lid = lesson(store)
    store.update_lesson(lid, None, "reinforce", "", reinforced=2)
    (tmp_path / "ok.py").write_text(BAD)  # this task passed, and its result has a bare except
    tid = store.create_task("write code", str(tmp_path))
    applied = apply_updates(store, tid, [promote(lid)], ctx={"passed": True, "cwd": str(tmp_path), "changed": ["ok.py"]})
    assert applied["promote"] == [] and "would have failed this task" in applied["skipped"][0]["why"]


def test_demote_and_retire_remove_checks(tmp_path):
    store = Store(tmp_path / "h.db")
    lid = lesson(store)
    store.update_lesson(lid, None, "reinforce", "", reinforced=2)
    tid = store.create_task("write code", None)
    cid = apply_updates(store, tid, [promote(lid)], ctx={"passed": True})["promote"][0]
    applied = apply_updates(store, tid, [op("demote", lid, "it blocked fine code")])
    assert applied["demote"] == [cid] and store.check(cid)["status"] == "retired"
    assert store.lesson(lid)["status"] == "active"  # the lesson stays
    assert apply_updates(store, tid, [op("demote", lid)])["skipped"][0]["why"] == "lesson has no active check"

    cid2 = apply_updates(store, tid, [promote(lid)], ctx={"passed": True})["promote"][0]
    apply_updates(store, tid, [op("retire", lid)])
    assert store.check(cid2)["status"] == "retired"


def test_auto_retired_lesson_takes_its_check_along(tmp_path):
    store = Store(tmp_path / "h.db")
    lid = lesson(store)
    cid = checklib.create(store, "forbid", {"pattern": "x"}, "m", lesson_id=lid)
    for i in range(4):
        store.record_lesson_use(f"t{i}", lid)
        score_recalled(store, f"t{i}", succeeded=False)
    assert store.check(cid)["status"] == "retired"


def test_end_to_end_mistake_recurs_gets_promoted_then_blocked(tmp_path):
    """Task 1: the lesson is recalled, the executor still writes a bare except, Claude's check makes it
    retry and it gets fixed. Reflection promotes the lesson. Task 2: the same mistake is now stopped
    by the gate before Claude is asked."""
    s = Settings(db_path=tmp_path / "h.db")
    store = Store(s.db_path)
    lid = lesson(store)
    ws1, ws2 = tmp_path / "ws1", tmp_path / "ws2"
    ws1.mkdir(), ws2.mkdir()

    orch = ScriptedOrchestrator([False, True, True], reflections=[[promote(lid)], []])
    ex1 = FileExecutor([{"app.py": BAD}, {"app.py": GOOD}])
    t1, res1 = asyncio.run(Harness(s, store, orch, ex1).run_task("write app.py with error handling", str(ws1)))
    assert res1.passed
    update = [e["payload"] for e in store.events(t1) if e["phase"] == "update"][0]
    assert len(update["applied"]["promote"]) == 1, update
    cid = update["applied"]["promote"][0]
    assert "needed 1 retry" in store.check_history(cid)[0]["detail"]
    assert "ENFORCED by check" not in orch.reflect_inputs[0][1]  # promoted during this reflection, not before

    ex2 = FileExecutor([{"app.py": BAD}, {"app.py": GOOD}])
    t2, res2 = asyncio.run(Harness(s, store, orch, ex2).run_task("write app.py with error handling", str(ws2)))
    assert res2.passed
    phases = [e["phase"] for e in store.events(t2)]
    assert phases.count("check") == 1  # attempt 1 never reached Claude
    assert "bare except" in ex2.calls[1][1]
    assert store.check(cid)["catches"] == 1
    assert f"ENFORCED by check [{cid}]" in orch.reflect_inputs[1][1]
