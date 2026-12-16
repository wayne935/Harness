"""Level 1, task-level recursion: Propose -> Probe -> Compose.

    solve(goal, depth):
        proposal = Propose(goal)
        if proposal is atomic:
            repeat up to max_attempts:
                output = executor runs proposal.instructions        (Probe)
                check  = orchestrator checks output vs criteria
                if passed: return output
                else: executor gets the feedback as a follow-up
        else (split):
            results = [solve(sub, depth + 1) for sub in subgoals]  (recursion)
            return Compose(goal, results)

Level 2 (cross-task) wraps around it, see `learning.py`:
    Recall  relevant lessons are handed to every Propose
    Reflect after the task, Claude reviews the trace
    Update  Claude edits the playbook of lessons

Automatic checks (see `checks.py`) gate every Probe: after each executor run
the harness runs the rules that apply, and a failure goes straight back to the
executor without asking Claude. They run once more over the whole task at the end.

Every step is written to the Store, which is what the dashboard shows.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from . import checks as checklib
from . import learning
from .config import Settings
from .executor import Executor
from .orchestrator import Orchestrator
from .store import Store


@dataclass
class NodeResult:
    goal: str
    result: str
    passed: bool


class Harness:
    def __init__(self, settings: Settings, store: Store, orchestrator: Orchestrator, executor: Executor):
        self.s = settings
        self.store = store
        self.orch = orchestrator
        self.exec = executor
        self._goal = ""  # the task's top-level goal; checks match against it

    async def run_task(self, goal: str, cwd: str | None = None, task_id: str | None = None,
                       grader=None) -> tuple[str, NodeResult]:
        """Solve a goal. `grader`, if given, is an async fn(task_id, result) -> (passed, notes)
        that checks the work objectively (tests, files). Its verdict, not Claude's, decides the
        task's status and is what the learning loop learns from."""
        # The dashboard creates the task row first so it can return the id right away.
        task_id = task_id or self.store.create_task(goal, cwd)
        self.store.log(task_id, None, "harness", "task_start", {"goal": goal, "cwd": cwd})
        self._goal = goal
        # snapshot when checks apply, or when learning may want to replay a new check on this task's changes
        task_before = await self._snapshot(cwd, always=self.s.learn)
        try:
            res = await self._solve(task_id, None, goal, context="", depth=0, cwd=cwd)
        except Exception as e:
            self.store.log(task_id, None, "harness", "error", {"error": f"{type(e).__name__}: {e}"})
            self.store.finish_task(task_id, "failed", str(e))
            raise
        # --- final gate: every applicable check over everything the task changed ---
        final = await self._gate(task_id, None, cwd, task_before, stages=("probe", "final"), attempt=None)
        if final is not None and not final[0] and res.passed:
            res = NodeResult(res.goal, res.result + "\n\n" + final[1], False)
        self_passed = res.passed
        if grader is not None:
            try:
                passed, notes = await grader(task_id, res)
            except Exception as e:
                passed, notes = False, f"grader crashed: {type(e).__name__}: {e}"
            self.store.log(task_id, None, "harness", "grade", {"passed": passed, "self_passed": self_passed, "notes": notes})
            res = NodeResult(res.goal, res.result, passed)
        self.store.finish_task(task_id, "succeeded" if res.passed else "failed", res.result)
        self.store.log(task_id, None, "harness", "task_end", {"passed": res.passed})
        changed = None
        if task_before is not None:
            changed = checklib.changed(task_before, await asyncio.to_thread(checklib.snapshot, cwd))
        await self.learn(task_id, res.passed, {"passed": res.passed, "cwd": cwd, "changed": changed})
        return task_id, res

    async def learn(self, task_id: str, passed: bool, ctx: dict | None = None) -> None:
        """Level 2: score recalled lessons, then Reflect -> Update. Never fails the task."""
        retired = learning.score_recalled(self.store, task_id, passed)
        if retired:
            self.store.log(task_id, None, "harness", "auto_retire", {"lessons": retired})
        if not self.s.learn:
            return
        try:
            task = self.store.task(task_id)
            related = learning.recall(self.store, task["goal"], self.s.recall_limit * 2)
            # also show lessons used on this task, so Claude can reinforce or retire them
            used = [self.store.lesson(i) for i in self.store.task_lesson_ids(task_id)]
            seen, pool = set(), []
            for les in used + related:
                if les and les["id"] not in seen and les["status"] == "active":
                    seen.add(les["id"]); pool.append(les)
            trace = learning.build_trace(self.store, task_id)
            refl = await self.orch.reflect(trace, learning.format_lessons(pool, self.store.checks("active")))
            self.store.log(task_id, None, "orchestrator", "reflect", refl.model_dump(exclude={"ops"}))
            applied = learning.apply_updates(self.store, task_id, refl.ops, ctx=ctx or {"passed": passed})
            self.store.log(task_id, None, "orchestrator", "update", {
                "ops": [op.model_dump() for op in refl.ops], "applied": applied,
            })
        except Exception as e:
            self.store.log(task_id, None, "harness", "error", {"error": f"learning failed: {type(e).__name__}: {e}"})

    # --- automatic checks ---------------------------------------------------------
    async def _snapshot(self, cwd, always=False):
        if not cwd:
            return None
        if not always and not checklib.applicable(self.store.checks("active"), self._goal, cwd):
            return None
        return await asyncio.to_thread(checklib.snapshot, cwd)

    async def _gate(self, task_id, node, cwd, before, stages, attempt):
        """Run the checks for these stages on files changed since `before`.
        Returns None if there was nothing to check, else (passed, feedback)."""
        if before is None:
            return None
        todo = [c for c in checklib.applicable(self.store.checks("active"), self._goal, cwd) if c["stage"] in stages]
        if not todo:
            return None
        after = await asyncio.to_thread(checklib.snapshot, cwd)
        files = checklib.changed(before, after)
        results = await asyncio.to_thread(checklib.run_checks, todo, cwd, files)
        self.store.count_check_runs([(r.check_id, r.passed) for r in results])
        passed = all(r.passed for r in results)
        self.store.log(task_id, node, "harness", "gate", {
            "attempt": attempt, "stage": "probe" if attempt is not None else "final", "passed": passed,
            "changed": files[:50], "results": [r.as_dict() for r in results],
        })
        return passed, "" if passed else checklib.feedback(results)

    async def _solve(self, task_id, parent_id, goal, context, depth, cwd) -> NodeResult:
        node = self.store.create_node(task_id, parent_id, depth, goal)
        log = lambda actor, phase, payload: self.store.log(task_id, node, actor, phase, payload)  # noqa: E731

        # --- Recall (Level 2 feeding Level 1) -----------------------------------
        recalled = learning.recall(self.store, goal, self.s.recall_limit)
        if recalled:
            for les in recalled:
                self.store.record_lesson_use(task_id, les["id"])
            log("harness", "recall", {"lessons": [{"id": x["id"], "text": x["text"]} for x in recalled]})

        # --- Propose -----------------------------------------------------------
        lessons = learning.format_lessons(recalled)
        enforced = checklib.applicable(self.store.checks("active"), self._goal, cwd)
        if enforced:
            lessons += ("\n" if lessons else "") + (
                "These rules are enforced by automatic checks after every executor run; "
                "include them in executor instructions:\n" + checklib.describe(enforced))
        proposal = await self.orch.propose(goal, context, depth, self.s.max_depth, self.s.max_subtasks,
                                           lessons=lessons)
        self.store.set_node_kind(node, proposal.kind)
        log("orchestrator", "propose", proposal.model_dump())

        if proposal.kind == "atomic":
            res = await self._probe(task_id, node, goal, proposal, cwd, whole_task=depth == 0)
        else:
            # --- Recurse into sub-goals, then Compose ---------------------------
            children: list[NodeResult] = []
            for sub in proposal.subgoals:
                sibling_notes = "\n".join(
                    f"- {c.goal}: {'passed' if c.passed else 'FAILED'} - {c.result[:500]}" for c in children
                )
                sub_context = f"Parent goal: {goal}\nApproach: {proposal.approach}\n" + (
                    f"Earlier sub-goal results:\n{sibling_notes}" if children else ""
                )
                children.append(await self._solve(task_id, node, sub, sub_context, depth + 1, cwd))

            comp = await self.orch.compose(goal, [(c.goal, c.result, c.passed) for c in children])
            log("orchestrator", "compose", comp.model_dump())
            res = NodeResult(goal, comp.result, comp.passed)

        self.store.finish_node(node, "succeeded" if res.passed else "failed", res.result)
        return res

    async def _probe(self, task_id, node, goal, proposal, cwd, whole_task=False) -> NodeResult:
        log = lambda actor, phase, payload: self.store.log(task_id, node, actor, phase, payload)  # noqa: E731
        # when this one step is the whole task, "final" checks can run here too, with retries
        stages = ("probe", "final") if whole_task else ("probe",)
        before = await self._snapshot(cwd)
        session_id = None
        last_summary = ""
        last_feedback = ""
        for attempt in range(1, self.s.max_attempts + 1):
            if attempt == 1 or not session_id:
                prompt = proposal.instructions
                if attempt > 1:
                    prompt += f"\n\nA previous attempt fell short. Feedback:\n{last_feedback}"
                log("harness", "probe_send", {"attempt": attempt, "prompt": prompt})
                out = await self.exec.run(prompt, cwd)
            else:
                log("harness", "probe_send", {"attempt": attempt, "follow_up": last_feedback})
                out = await self.exec.follow_up(session_id, last_feedback, cwd)
            session_id = out.session_id or session_id
            log("executor", "probe_result", {
                "attempt": attempt, "output": out.output, "session_id": session_id, "is_error": out.is_error,
            })

            gate = await self._gate(task_id, node, cwd, before, stages, attempt)
            if gate is not None and not gate[0]:
                # a known rule is broken: back to the executor without asking Claude
                last_feedback = gate[1]
                last_summary = f"{out.output[:1000]}\n\n{gate[1]}"
                continue
            output = out.output
            if gate is not None:
                output += "\n\n[harness] All automatic checks passed on the changed files."
            check = await self.orch.check(goal, proposal, output)
            log("orchestrator", "check", {"attempt": attempt, **check.model_dump()})
            if check.passed:
                return NodeResult(goal, check.summary or out.output, True)
            last_feedback = check.feedback or "The result did not meet the success criteria. Try again."
            last_summary = check.summary or out.output

        return NodeResult(goal, last_summary, False)
