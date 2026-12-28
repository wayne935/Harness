"""Asking the user before a vague task starts, and never getting stuck when nobody answers."""

import asyncio
import sys

import pytest
from fastapi.testclient import TestClient

from harness.cli import _ask_user
from harness.config import Settings
from harness.executor import MockExecutor
from harness.learning import build_trace
from harness.loop import CannotResume, Harness, claim, open_questions, submit_answers
from harness.orchestrator import Question, tidy_questions
from harness.server import create_app
from harness.store import Store
from test_loop import ScriptedOrchestrator
from test_stop import until

QS = [Question(question="Which format?", options=["CSV", "JSON"], suggested="CSV"),
      Question(question="Keep old files?", options=["Yes", "No"], suggested="Yes")]


def setup(tmp_path, mode, goal="export it", questions=QS):
    s = Settings(db_path=tmp_path / "h.db")
    store = Store(s.db_path)
    orch, ex = ScriptedOrchestrator([True] * 5), MockExecutor()
    orch.questions = questions
    tid = store.create_task(goal, None, {"questions": mode} if mode else {})
    return Harness(s, store, orch, ex), store, orch, tid


def phases(store, tid):
    return [e["phase"] for e in store.events(tid)]


def run(h, store, tid):
    return asyncio.run(h.run_task(store.task(tid)["goal"], task_id=tid))


def test_waits_before_any_work_then_runs_with_the_answers(tmp_path):
    h, store, orch, tid = setup(tmp_path, "ask", "SPLIT export")
    run(h, store, tid)
    assert store.task(tid)["status"] == "waiting"
    assert "probe_send" not in phases(store, tid)
    assert [q["question"] for q in open_questions(store, tid)] == ["Which format?", "Keep old files?"]
    with pytest.raises(CannotResume, match="waiting for your answers"):
        claim(store, tid)

    submit_answers(store, tid, ["XML, please", ""])
    with pytest.raises(CannotResume):  # a second click can't start it twice
        submit_answers(store, tid, None)
    asyncio.run(h.resume_task(tid, claimed=True))
    assert store.task(tid)["status"] == "succeeded"
    # planned again, because the first plan was for the suggested answers; and not asked again
    goal, _, ask = orch.proposed[1]
    assert "- Which format? XML, please" in goal and "- Keep old files? Yes" in goal and not ask
    # every step hears about the decisions
    assert all("XML, please" in context for _, context, _ in orch.proposed[2:]) and len(orch.proposed) == 4
    assert "ANSWERED BY THE USER: Which format? -> XML, please" in build_trace(store, tid)


def test_taking_the_suggestions_keeps_the_plan(tmp_path):
    h, store, orch, tid = setup(tmp_path, "ask")
    run(h, store, tid)
    submit_answers(store, tid, None)
    asyncio.run(h.resume_task(tid, claimed=True))
    assert store.task(tid)["status"] == "succeeded" and len(orch.proposed) == 1


def test_assume_never_waits_and_says_what_was_assumed(tmp_path):
    h, store, orch, tid = setup(tmp_path, "assume")
    run(h, store, tid)
    assert store.task(tid)["status"] == "succeeded" and len(orch.proposed) == 1
    p = next(e["payload"] for e in store.events(tid) if e["phase"] == "answers")
    assert p["assumed"] and [a["answer"] for a in p["answers"]] == ["CSV", "Yes"]


@pytest.mark.parametrize("mode,questions", [("", QS), ("ask", [])])
def test_no_questions_no_waiting(tmp_path, mode, questions):
    h, store, orch, tid = setup(tmp_path, mode, questions=questions)
    run(h, store, tid)
    assert store.task(tid)["status"] == "succeeded" and "answers" not in phases(store, tid)


def test_interrupted_right_after_answering(tmp_path):
    """Claude hits a limit while planning again: the answers are kept."""
    h, store, orch, tid = setup(tmp_path, "ask")
    run(h, store, tid)
    submit_answers(store, tid, ["JSON"])
    real = orch.propose

    async def limit(*a, **k):
        raise RuntimeError("usage limit reached")

    orch.propose = limit
    with pytest.raises(RuntimeError):
        asyncio.run(h.resume_task(tid, claimed=True))
    assert store.task(tid)["status"] == "paused"
    orch.propose = real
    asyncio.run(h.resume_task(tid))
    assert store.task(tid)["status"] == "succeeded" and "Which format? JSON" in orch.proposed[-1][0]


def test_tidy_questions():
    q = lambda text, options, suggested: Question(question=text, options=options, suggested=suggested)  # noqa: E731
    got = tidy_questions([q("a", ["1", "1", " "], "2"), q("", ["1"], "1"), q("b", [], ""), q("c", ["1", "2"], ""),
                          q("d", list("12345"), "5"), q("e", ["1"], "1")])
    assert [(x.question, x.options, x.suggested) for x in got] == [
        ("a", ["2", "1"], "2"), ("c", ["1", "2"], "1"), ("d", ["5", "1", "2", "3"], "5")]


def test_terminal_answers(monkeypatch):
    typed = iter(["2", "", "9"])
    monkeypatch.setattr("builtins.input", lambda *_: next(typed))
    assert _ask_user([q.model_dump() for q in (*QS, QS[0])]) == ["JSON", "", "9"]


def test_over_http(tmp_path):
    s = Settings(db_path=tmp_path / "h.db", workspace_root=tmp_path / "ws")

    def orch():
        o = ScriptedOrchestrator([True])
        o.questions = QS
        return o

    with TestClient(create_app(s, Store(s.db_path), orch)) as c:
        status = lambda: c.get(f"/api/tasks/{tid}").json()["task"]["status"]  # noqa: E731
        tid = c.post("/api/tasks", json={"goal": "x", "mock": True, "questions": "ask"}).json()["task_id"]
        until(lambda: status() == "waiting")
        assert c.post(f"/api/tasks/{tid}/resume", json={}).status_code == 409
        assert c.post("/api/tasks/nope/answer", json={}).status_code == 404
        assert c.post(f"/api/tasks/{tid}/answer", json={"answers": ["JSON"]}).status_code == 202
        until(lambda: status() == "succeeded")
        assert c.post(f"/api/tasks/{tid}/answer", json={}).status_code == 409
        assert c.post("/api/tasks", json={"goal": "x", "questions": "maybe"}).status_code == 422


def test_a_repair_after_a_restart_still_knows_the_decisions(tmp_path):
    """The first step's row holds the goal as typed, so the answers have to come from the log."""
    s = Settings(db_path=tmp_path / "h.db", learn=False)
    store, orch = Store(s.db_path), ScriptedOrchestrator([True] * 9)
    orch.questions = QS
    folder = tmp_path / "work"
    folder.mkdir()

    class Fixer(MockExecutor):
        stop = True

        async def run(self, prompt, cwd):
            if "Final checks on the whole result" in prompt:
                if Fixer.stop:
                    Fixer.stop = False
                    raise KeyboardInterrupt
                (folder / "ok").write_text("x")
            self.prompts = [*getattr(self, "prompts", []), prompt]
            return await super().run(prompt, cwd)

    ex = Fixer()
    py = f'"{sys.executable}"' if " " in sys.executable else sys.executable
    tid = store.create_task("SPLIT export", str(folder), {
        "questions": "assume", "verify": py + ' -c "import os,sys; sys.exit(not os.path.exists(\'ok\'))"'})
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(Harness(s, store, orch, ex).run_task("SPLIT export", str(folder), task_id=tid))
    asyncio.run(Harness(s, store, orch, ex).resume_task(tid))
    assert store.task(tid)["status"] == "succeeded"
    assert "Which format? CSV" in ex.prompts[-1] and "Final checks" in ex.prompts[-1]
