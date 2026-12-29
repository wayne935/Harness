import asyncio
import sys
from pathlib import Path

from harness.config import Settings
from harness.executor import AgyBridgeExecutor, MockExecutor
from harness.loop import Harness
from harness.orchestrator import Check, Composition, LessonOp, Proposal, Question, Reflection, Replan
from harness.store import Store


class ScriptedOrchestrator:
    """Fake Claude: splits the root goal once, then marks leaves atomic."""

    def __init__(self, check_results: list[bool], reflections: list[list[LessonOp]] | None = None):
        self.check_results = list(check_results)
        self.reflections = list(reflections or [])
        self.seen_lessons: list[str] = []
        self.evidence: list[str] = []
        self.replans: list[Replan] = []  # scripted answers; default: carry on
        self.problems: list[str] = []
        self.reflect_inputs: list[tuple[str, str]] = []
        self.questions: list[Question] = []  # asked with the first proposal, if asking is allowed
        self.proposed: list[tuple[str, str, bool]] = []

    async def propose(self, goal, context, depth, max_depth, max_subtasks, lessons="", ask=False):
        self.seen_lessons.append(lessons)
        self.proposed.append((goal, context, ask))
        questions = self.questions if ask else []
        if depth == 0 and goal.startswith("SPLIT"):
            return Proposal(approach="two parts", kind="split", instructions="",
                            success_criteria=["both parts"], subgoals=["part A", "part B"], questions=questions)
        return Proposal(approach="just do it", kind="atomic", instructions=f"do {goal}",
                        success_criteria=["it is done"], subgoals=[], questions=questions)

    async def check(self, goal, proposal, output, evidence=""):
        self.evidence.append(evidence)
        ok = self.check_results.pop(0) if self.check_results else True
        return Check(passed=ok, summary=f"summary of {goal}", feedback="" if ok else "fix it")

    async def compose(self, goal, children):
        return Composition(passed=all(ok for _, _, ok in children),
                           result=" + ".join(r for _, r, _ in children), gaps="")

    async def replan(self, goal, approach, children, problem, remaining, max_subtasks, can_replace):
        self.problems.append(problem)
        return self.replans.pop(0) if self.replans else Replan(action="continue", reason="independent", subgoals=[])

    async def reflect(self, trace, lessons):
        self.reflect_inputs.append((trace, lessons))
        ops = self.reflections.pop(0) if self.reflections else []
        return Reflection(summary="reflected", went_well=[], went_wrong=[], ops=ops)


def make(tmp_path, checks, **kw):
    s = Settings(db_path=tmp_path / "h.db", **kw)
    store = Store(s.db_path)
    ex = MockExecutor()
    return Harness(s, store, ScriptedOrchestrator(checks), ex), store, ex


def test_atomic_task_passes_first_try(tmp_path):
    h, store, ex = make(tmp_path, [True])
    task_id, res = asyncio.run(h.run_task("write hello.py"))
    assert res.passed
    assert store.task(task_id)["status"] == "succeeded"
    phases = [e["phase"] for e in store.events(task_id)]
    assert phases == ["task_start", "propose", "probe_send", "probe_result", "check", "task_end", "reflect", "update"]


def test_retry_uses_follow_up_then_passes(tmp_path):
    h, store, ex = make(tmp_path, [False, True])
    _, res = asyncio.run(h.run_task("write hello.py"))
    assert res.passed
    assert [c[0] for c in ex.calls] == ["run", "follow_up"]
    assert ex.calls[1][1] == "fix it"


def test_gives_up_after_max_attempts(tmp_path):
    h, store, ex = make(tmp_path, [False, False, False], max_attempts=3)
    task_id, res = asyncio.run(h.run_task("impossible"))
    assert not res.passed
    assert len(ex.calls) == 3
    assert store.task(task_id)["status"] == "failed"


def test_split_recurses_and_composes(tmp_path):
    h, store, ex = make(tmp_path, [True, True])
    task_id, res = asyncio.run(h.run_task("SPLIT build app"))
    assert res.passed
    nodes = store.nodes(task_id)
    assert [(n["depth"], n["kind"]) for n in nodes] == [(0, "split"), (1, "atomic"), (1, "atomic")]
    assert nodes[1]["parent_id"] == nodes[0]["id"]
    assert res.result == "summary of part A + summary of part B"


def test_agy_bridge_executor_over_real_mcp_stdio():
    server = str(Path(__file__).with_name("fake_agy_bridge.py"))

    async def go():
        async with AgyBridgeExecutor([sys.executable, server]) as ex:
            first = await ex.run("make a file", cwd="/tmp")
            second = await ex.follow_up(first.session_id, "and test it", cwd="/tmp")
            return first, second

    first, second = asyncio.run(go())
    assert "did: make a file" in first.output
    assert first.session_id == "sess-123"
    assert "followed up on sess-123: and test it" in second.output


def test_a_retry_reaches_the_same_bridge_session(tmp_path):
    server = str(Path(__file__).with_name("fake_agy_bridge.py"))
    store = Store(tmp_path / "h.db")

    async def go():
        async with AgyBridgeExecutor([sys.executable, server]) as ex:
            return await Harness(Settings(learn=False), store, ScriptedOrchestrator([False, True]), ex).run_task("one thing")

    task_id, res = asyncio.run(go())
    assert res.passed
    sent = [e["payload"] for e in store.events(task_id) if e["phase"] == "probe_send"]
    assert [("follow_up" in p) for p in sent] == [False, True]


def test_session_id_comes_only_from_the_bridges_own_line():
    from types import SimpleNamespace as NS

    from harness.executor import _parse_tool_result

    def parse(text):
        return _parse_tool_result(NS(content=[NS(type="text", text=text)])).session_id

    talk = "I set session_id = request.cookies and renamed session: old (use follow_up)."
    assert parse(talk) is None
    assert parse(talk + "\n\n---\n[agy-bridge] model: agy default") is None
    footer = "[agy-bridge] model: Gemini 3 Flash (High) | note: x | session: 1f-2_b (use follow_up to continue)"
    assert parse(f"{talk}\r\n\r\n---\r\n{footer}") == "1f-2_b"


def test_the_time_limit_reaches_the_bridge(monkeypatch):
    monkeypatch.delenv("AGY_TIMEOUT", raising=False)
    server = str(Path(__file__).with_name("fake_agy_bridge.py"))

    async def go():
        async with AgyBridgeExecutor([sys.executable, server], timeout_s=1800) as ex:
            return await ex.run("x", cwd=None)

    assert "timeout: 1800" in asyncio.run(go()).output
