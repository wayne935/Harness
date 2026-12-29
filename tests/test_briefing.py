"""What Claude and Antigravity are told before they work."""

import asyncio

from test_loop import ScriptedOrchestrator

from harness import briefing
from harness.config import Settings
from harness.executor import ExecResult
from harness.loop import Harness
from harness.orchestrator import Proposal
from harness.store import Store

FOOTER = "\n\n---\n[agy-bridge] model: fake | session: s1 (use follow_up to continue)"


class Planner(ScriptedOrchestrator):
    """Splits goals found in `plans`, everything else is one step."""

    def __init__(self, plans, checks=()):
        super().__init__(list(checks))
        self.plans, self.seen = plans, {}

    async def propose(self, goal, context, depth, max_depth, max_subtasks, lessons="", ask=False):
        self.seen[goal] = context
        subs = self.plans.get(goal, [])
        return Proposal(approach="a", kind="split" if subs else "atomic", instructions="" if subs else f"do {goal}",
                        success_criteria=["prints a total"], subgoals=subs)


class Writer:
    """Fake Antigravity: writes one file per run and gives a long report."""

    def __init__(self, folder):
        self.folder, self.prompts = folder, []

    async def run(self, prompt, cwd):
        self.prompts.append(prompt)
        n = len(self.prompts)
        (self.folder / f"out{n}.py").write_text("x = 1\n")
        return ExecResult(f"START{n} " + "." * 1500 + f" END{n}" + FOOTER, "s1")

    async def follow_up(self, session_id, question, cwd):
        self.prompts.append(question)
        return ExecResult("fixed" + FOOTER, session_id)


def run(tmp_path, orch, goal="ROOT"):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "app.py").write_text("print(1)\n")
    ex, store = Writer(ws), Store(tmp_path / "h.db")
    _, res = asyncio.run(Harness(Settings(learn=False), store, orch, ex).run_task(goal, str(ws)))
    return ex, res


def test_claude_plans_knowing_the_folder(tmp_path):
    orch = Planner({"ROOT": ["one", "two"]})
    _, res = run(tmp_path, orch)
    assert res.passed
    assert "- app.py (" in orch.seen["ROOT"] and "out1.py" not in orch.seen["ROOT"]
    assert "- out1.py (" in orch.seen["two"]  # as it is now, not as it was when the task began
    assert orch.seen["two"].count("WORKING FOLDER") == 1


def test_antigravity_gets_the_criteria(tmp_path):
    ex, _ = run(tmp_path, Planner({}, [False, True]))
    assert ex.prompts[0].startswith("do ROOT") and "- prints a total" in ex.prompts[0]
    assert "prints a total" not in ex.prompts[1]  # the same session already has them


def test_the_next_step_gets_the_whole_report_and_the_files(tmp_path):
    orch = Planner({"ROOT": ["one", "two"]})
    run(tmp_path, orch)
    seen = orch.seen["two"]
    assert "START1" in seen and "END1" in seen and "out1.py (added)" in seen and "[agy-bridge]" not in seen


def test_nested_steps_know_what_came_before_their_parent(tmp_path):
    orch = Planner({"ROOT": ["one", "two"], "two": ["two-a", "two-b"]})
    run(tmp_path, orch)
    assert "END1" in orch.seen["two-b"] and "END2" in orch.seen["two-b"]
    assert orch.seen["two-b"].count("WORKING FOLDER") == 1


def test_many_long_reports_stay_within_limits_latest_first(tmp_path):
    steps = [f"s{i}" for i in range(1, 6)]
    orch = Planner({"ROOT": steps})

    class Chatty(Writer):
        async def run(self, prompt, cwd):
            out = await super().run(prompt, cwd)
            return ExecResult(f"HEAD{len(self.prompts)} " + "y" * 20_000 + FOOTER, out.session_id)

    ws = tmp_path / "ws"
    ws.mkdir()
    asyncio.run(Harness(Settings(learn=False), Store(tmp_path / "h.db"), orch, Chatty(ws)).run_task("ROOT", str(ws)))
    assert all(f"HEAD{i}" in orch.seen["s5"] for i in range(1, 5))
    assert len(orch.seen["s5"]) < briefing.HANDOVER + 4 * briefing.RESULT + 3000


def test_overview_shows_rules_but_never_private_files(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Use tabs.")
    (tmp_path / "CLAUDE.md").write_text("Use tabs.")
    (tmp_path / "readme.md").write_text("A shop." + "z" * 9000)
    (tmp_path / ".env").write_text("KEY=hunter2")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "a.js").write_text("1")
    text = briefing.overview(tmp_path)
    assert text.count("Use tabs.") == 1 and "A shop." in text and len(text) < 5000
    assert "- .env (" in text and "hunter2" not in text and "a.js" not in text
    assert briefing.overview(None) == ""


def test_overview_of_a_big_folder_lists_the_top_and_counts_the_rest(tmp_path):
    (tmp_path / "deep").mkdir()
    for i in range(300):
        (tmp_path / "deep" / f"f{i:03}.txt").write_text("")
    (tmp_path / "main.py").write_text("")
    text = briefing.overview(tmp_path)
    assert "- main.py (0)" in text and "101 more in deep/" in text and text.count("\n- ") == briefing.MAX_LISTED + 1


def test_an_empty_folder_is_said_to_be_empty(tmp_path):
    assert "empty" in briefing.overview(tmp_path)
