"""Level 1, task-level recursion: Propose -> Probe -> Compose.

    solve(goal, depth):
        proposal = Propose(goal)
        if proposal is atomic:
            repeat up to max_attempts:
                output   = executor runs proposal.instructions      (Probe)
                evidence = the harness looks at what really changed, and runs your verify command
                check    = orchestrator checks output and evidence vs criteria
                if passed: return output
                else: executor gets the feedback as a follow-up
        else (split):
            results = [solve(sub, depth + 1) for sub in subgoals]  (recursion)
                      when one fails: Replan (carry on, new sub-goals, or stop)
            return Compose(goal, results); if gaps remain: Replan again

    At the end the automatic checks and the verify command run over the whole task.
    When they pass, a new session that didn't do the work opens the result and uses it (see
    `tryout.py`). What any of them find goes back to the executor as a repair step.

Level 2 (cross-task) wraps around it, see `learning.py`:
    Recall  relevant lessons are handed to every Propose
    Reflect after the task, Claude reviews the trace
    Update  Claude edits the playbook of lessons

Automatic checks (see `checks.py`) gate every Probe: after each executor run
the harness runs the rules that apply, and a failure goes straight back to the
executor without asking Claude.

Small tasks go direct first: when the choice is left to the harness ("auto"), a task with a verify command (and a goal that
isn't a long document) goes to Antigravity straight away in the user's own words, with no plan from Claude.
    verify command fails      -> TakeOver: Claude plans the rest, and the loop above goes on from there
    passes, and proves it     -> done, without one Claude call
    passes, but proves little -> Claude checks the work once
The harness runs the command and never takes Antigravity's word for it. Passing proves something only
if the same command failed before the work began and Antigravity didn't touch what decides it (tests
and their settings, see `evidence.judges`). A task given to both ("team") always takes the loop above, and
`direct_first = false` makes "auto" do the same.

A task can also be given to Claude or Antigravity alone. Then there is one step, passed on in the
user's own words: no plan, no second opinion and no reflection, so Antigravity alone uses no Claude
calls. Recalled lessons, automatic checks, the verify command and restore points still apply.

Every step is written to the Store, which is what the dashboard shows. It is also
what makes a task resumable: if Claude or Antigravity can't be reached (say, a usage
limit), the task is paused, and `resume_task` walks the same code again, taking every
decision already in the log from there instead of asking for it a second time.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from . import checks as checklib
from . import briefing, evidence, learning, limits, restore, sources, tryout
from .config import Settings
from .executor import ExecResult, Executor, alone
from .orchestrator import Check, Composition, Orchestrator, Proposal, Replan
from .store import FolderBusy, Store

LONG_GOAL = 4000      # characters; a longer goal is no small task. Chinese and Japanese ones count double
_TIMED_OUT = re.compile(r"tim(?:ed|e)[ -]?out", re.IGNORECASE)
MAX_EXEC_ERRORS = 2   # executor errors in a row before the task is paused

_SIGN_IN = re.compile(r"not logged in|invalid api key|authentication|oauth|please run /login", re.IGNORECASE)


class ExecutorUnavailable(RuntimeError):
    """Antigravity keeps erroring; pausing beats burning through the rest of the plan."""


class NeedsAnswers(Exception):
    """Claude has questions for the user. The task waits until they are answered."""


class TakeOver(Exception):
    """Going direct wasn't enough. Claude takes the task over; `payload` is the `takeover` event."""

    def __init__(self, payload: dict):
        super().__init__(payload["why"])
        self.payload = payload


class Orphaned(RuntimeError):
    """The window or computer running the task was closed."""


class CannotResume(ValueError):
    """The task can't be resumed. The message says why."""


@dataclass
class NodeResult:
    goal: str
    result: str
    passed: bool


@dataclass
class ProbeState:
    """Where an atomic step stands, read back from its events."""
    attempts: int = 0                  # finished executor runs that were judged or await judging
    session_id: str | None = None
    feedback: str = ""
    summary: str = ""
    pending: ExecResult | None = None  # a run that finished but was not judged yet
    interrupted: bool = False          # a run was started and its result never arrived
    reviewed: bool = False             # Claude has judged this step before
    passed: str | None = None          # the summary, if the step already passed


class Harness:
    def __init__(self, settings: Settings, store: Store, orchestrator: Orchestrator | None, executor: Executor):
        self.s = settings
        self.store = store
        self.orch = orchestrator  # not needed for a task one of them does alone
        self.exec = executor
        self._goal = ""  # the task's top-level goal; checks match against it
        self._verify = ""  # the task's verify command
        self._pages: dict[str, sources.Page] = {}  # cited pages already opened
        self._questions = "off"  # what to do with Claude's questions: ask | assume | off
        self._alone: str | None = None  # "claude" or "antigravity" if one of them does the whole task
        self._way = "full"  # how the task is done: direct | full | alone
        self._decisions = ""  # the user's answers (or the assumed ones), as text for every plan

    async def run_task(self, goal: str, cwd: str | None = None, task_id: str | None = None,
                       grader=None, verify: str | None = None) -> tuple[str, NodeResult]:
        """Solve a goal. `grader`, if given, is an async fn(task_id, result) -> (passed, notes)
        that checks the work objectively (tests, files). Its verdict, not Claude's, decides the
        task's status and is what the learning loop learns from.

        `verify` is a shell command from the user (never from an agent) that must exit 0 for the
        task to succeed."""
        # The dashboard creates the task row first so it can return the id right away.
        task_id = task_id or self.store.create_task(goal, cwd, {"verify": verify} if verify else None)
        self.store.log(task_id, None, "harness", "task_start", {"goal": goal, "cwd": cwd})
        return await self._drive(task_id, grader)

    async def resume_task(self, task_id: str, force: bool = False, claimed: bool = False) -> tuple[str, NodeResult]:
        """Carry on with a paused task where it stopped. `claimed`: the caller already called claim()."""
        if not claimed:
            claim(self.store, task_id, force)
        self.store.log(task_id, None, "harness", "resume", {})
        return await self._drive(task_id)

    async def _drive(self, task_id: str, grader=None) -> tuple[str, NodeResult]:
        task = self.store.task(task_id)
        goal, cwd = task["goal"], task["cwd"]
        self._goal, self._verify = goal, (task["options"].get("verify") or "") if cwd else ""
        self._alone = alone(task["options"])
        self._worker = "mock" if task["options"].get("mock") else self._alone or "antigravity"
        self._questions = "off" if self._alone else task["options"].get("questions") or "off"
        self._way = self._route(task_id, task)
        self.store.set_option(task_id, "models", {"claude": self.s.model, "antigravity": self.s.agy_model})
        # also for a task resumed after its first step finished, for example in the middle of a repair
        given = next((e["payload"] for e in self.store.events(task_id) if e["phase"] == "answers"), None)
        self._decisions = _decisions(given) if given else ""
        try:
            task_before = await self._baseline(task_id, "", cwd)
            root = next((n for n in self.store.nodes(task_id) if n["parent_id"] is None), None)
            res = await self._solve(task_id, None, goal, context="", depth=0, cwd=cwd, node=root)
            res = await self._finalize(task_id, res, cwd, task_before, graded=grader is not None)
            self_passed = res.passed
            if grader is not None:
                try:
                    passed, notes = await grader(task_id, res)
                except Exception as e:
                    passed, notes = False, f"grader crashed: {type(e).__name__}: {e}"
                self.store.log(task_id, None, "harness", "grade", {"passed": passed, "self_passed": self_passed, "notes": notes})
                res = NodeResult(res.goal, res.result, passed)
            # while the folder is still ours: once the task is finished, another one may start in it
            changed = None
            if task_before is not None:
                changed = checklib.changed(task_before, await asyncio.to_thread(checklib.snapshot, cwd))
                if restore.has_point(self.store, task_id):
                    await asyncio.to_thread(restore.save_end, self.store, task_id, cwd)
        except NeedsAnswers:
            self.store.finish_task(task_id, "waiting", None)
            return task_id, NodeResult(goal, "", False)
        except BaseException as e:  # also Ctrl+C and the dashboard shutting down
            pause(self.store, task_id, e)
            raise
        self.store.finish_task(task_id, "succeeded" if res.passed else "failed", res.result)
        self.store.log(task_id, None, "harness", "task_end", {"passed": res.passed})
        await self.learn(task_id, res.passed, {"passed": res.passed, "cwd": cwd, "changed": changed})
        return task_id, res

    def _route(self, task_id, task) -> str:
        """Which way the task goes. Decided once and kept with the task, together with why."""
        options = task["options"]
        if "route" in options:
            return options["route"]["way"]
        if self.store.nodes(task_id):  # begun before there was a choice
            return "alone" if self._alone else "full"
        size = len(task["goal"]) + len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", task["goal"]))
        way, why = ("alone", "chosen") if self._alone else ("full", "mock") if options.get("mock") else \
            ("full", "chosen") if options.get("who") != "auto" else ("full", "no_verify") if not self._verify else \
            ("full", "off") if not self.s.direct_first else ("full", "long") if size > LONG_GOAL else ("direct", "verify")
        self.store.set_option(task_id, "route", {"way": way, "why": why})
        return way

    async def _timed(self, task_id, who, what, call):
        """Await a call and note how long it took, also when it fails or is stopped."""
        began = time.monotonic()
        try:
            return await call
        finally:
            self.store.add_call(task_id, who, what, time.monotonic() - began)

    async def _finalize(self, task_id, res: NodeResult, cwd, before, graded=False) -> NodeResult:
        """The final gate: automatic checks over everything the task changed, the verify command, and using the result.
        What they find is sent back to the executor as a repair step, up to max_replans times."""
        root = next(n for n in self.store.nodes(task_id) if n["parent_id"] is None)
        repairs = [n for n in self.store.nodes(task_id) if n["parent_id"] == root["id"] and n["kind"] == "repair"]
        repaired = True
        if repairs and repairs[-1]["status"] == "running":  # resumed in the middle of a repair
            repaired = (await self._solve(task_id, root["id"], repairs[-1]["goal"], "", 1, cwd, node=repairs[-1])).passed
        used = len(repairs)
        while True:
            problems, tried = [], False
            final = await self._gate(task_id, None, cwd, before, stages=("probe", "final"), attempt=None)
            if final is not None and not final[0]:
                problems.append(final[1])
            # a whole task done in one step had its verify command run right after that step
            if res.passed and self._verify and (root["kind"] == "split" or used):
                ok, text = await self._run_verify(task_id, None, cwd, None)
                if not ok:
                    problems.append(text)
            if not problems and res.passed and not graded and (found := await self._try_out(task_id, cwd, before, used)):
                problems, tried = [found], True
            if not problems or not res.passed:
                return res
            problem = "\n\n".join(problems)
            # a task done in one step has already had its retries, unless using it is what brought this up
            if not (root["kind"] == "split" or tried or used) or used >= self.s.max_replans or not repaired:
                return NodeResult(res.goal, res.result + "\n\n" + problem, False)
            used += 1
            self.store.log(task_id, None, "harness", "repair", {"round": used, "problem": problem})
            fix = Proposal(
                approach="Fix what the final checks on the whole task found.", kind="atomic", subgoals=[],
                instructions=f"The work for this goal is already in the working folder:\n{self._with_decisions(res.goal)}\n\n"
                             f"Final checks on the whole result found problems:\n{problem}\n\n"
                             "Fix the cause in the existing work. Keep what already works, and don't weaken or "
                             "delete tests to make them pass.",
                success_criteria=["Every problem listed is fixed at its cause.",
                                  "No test was weakened, skipped or deleted to get there."])
            repaired = (await self._solve(task_id, root["id"], f"Repair round {used}: fix what the final checks found",
                                          "", 1, cwd, preset=fix)).passed

    async def _try_out(self, task_id, cwd, before, used: int) -> str:
        """Have a session that didn't do the work use the result (see `tryout.py`). Returns the problems found, or ""."""
        if not (self.s.tryout and cwd and before is not None and self._worker != "mock" and self.store.path) \
                or self._goal.startswith("[practice: "):  # practice tasks have tests of their own
            return ""
        events = self.store.events(task_id)
        # what a resumed task already did in this round
        since = events[max((i + 1 for i, e in enumerate(events) if e["phase"] == "repair"), default=0):]
        if done := tryout.last(since):
            return done["feedback"]
        log = lambda phase, payload: self.store.log(task_id, None, "harness", phase, payload)  # noqa: E731
        files = checklib.changed(before, await asyncio.to_thread(checklib.snapshot, cwd))
        if why := tryout.nothing_to_use(files):
            log("tryout", {"outcome": "skipped", "why": why, "feedback": ""})
            return ""
        # A task that Claude had no part in so far stays that way: then the tester's own verdict counts.
        by_claude = not self._alone and any(e["actor"] == "orchestrator" for e in events)
        round_, goal = used + 1, self._with_decisions(self._goal)
        results = [e["payload"] for e in since if e["phase"] == "tryout_result"]
        attempt, report, session, short = len(results), results[-1] if results else None, None, ""
        while True:
            if report is None or short:
                attempt += 1
                report, session = await self._use_it(task_id, cwd, goal, files, round_, attempt, session, short)
            dest = tryout.place(self.store, task_id) / f"{round_}-{attempt}"
            short = report["why"] if report["worked"] is None else ""
            by, feedback, summary = "tester", tryout.problems_text(report), ""
            if by_claude and not short:
                check = await self._ask(task_id, None, self.orch.judge_use, goal, tryout.as_text(report, dest),
                                        tryout.images(report, dest), report["altered"])
                by, summary = "claude", check.summary
                feedback = (check.problems.strip() or check.summary) if check.outcome == "problems" else ""
                short = (check.problems.strip() or check.summary) if check.outcome == "not_shown" else ""
            if short and attempt < tryout.TRIES and not report["timed_out"]:
                continue
            outcome = "not_tried" if short else "problems" if feedback else "works"
            if feedback:
                feedback = f"Somebody opened the result and used it the way its user would. It didn't work as asked:\n{feedback}"
            log("tryout", {"outcome": outcome, "by": by, "summary": summary, "why": short, "feedback": feedback,
                           "folder": f"{round_}-{attempt}",
                           **{k: report[k] for k in ("steps", "problems", "not_tried", "files", "altered")}})
            return feedback

    async def _use_it(self, task_id, cwd, goal, files, round_, attempt, session, short) -> tuple[dict, str | None]:
        """One run of the tester. Returns its report with the evidence already put away, and its session."""
        dest = tryout.place(self.store, task_id) / f"{round_}-{attempt}"
        errors = 0
        while True:
            guard = await asyncio.to_thread(tryout.Guard, self.store, task_id, cwd, self.s.restore_points)
            try:
                try:
                    folder = await asyncio.to_thread(tryout.prepare, cwd)
                except OSError as e:
                    out, folder = ExecResult(f"no folder for the evidence: {e}", is_error=True), None
                    errors = MAX_EXEC_ERRORS
                else:
                    features = next((p for p in ("docs/features.md", "FEATURES.md") if Path(cwd, p).is_file()), None)
                    prompt = tryout.instructions(goal, files, folder, features)
                    follow_up = tryout.again(short, folder) if short else ""
                    self.store.log(task_id, None, "harness", "tryout_send", {
                        "round": round_, "attempt": attempt, "prompt": follow_up or prompt})
                    call = self.exec.follow_up(session, follow_up, cwd) if session and short else \
                        self.exec.run(f"{prompt}\n\n{follow_up}".strip(), cwd)
                    out = await self._timed(task_id, self._worker, "tryout", call)
                report = {"worked": None, "steps": [], "problems": [], "not_tried": [], "files": {}, "why": out.output[:500]}
                if not out.is_error:
                    await asyncio.to_thread(shutil.rmtree, dest, True)
                    report = await asyncio.to_thread(tryout.collect, folder, dest)
            finally:  # also when the task is stopped: nothing of the tester's stays in the project
                tryout.clear(cwd)
                restored, altered = guard.put_back()
            timed_out = out.is_error and bool(_TIMED_OUT.search(out.output))
            if out.is_error and not timed_out and folder:
                errors += 1
                self.store.log(task_id, None, "harness", "tryout_error", {"error": out.output[:1000]})
                if errors < MAX_EXEC_ERRORS:
                    session = None
                    continue
                raise ExecutorUnavailable(f"{'Claude' if self._alone == 'claude' else 'Antigravity'} failed {errors} times in a row: {out.output[:500]}")
            report |= {"round": round_, "attempt": attempt, "restored": restored, "altered": altered,
                       "timed_out": timed_out or folder is None, "output": out.output[:3000]}
            self.store.log(task_id, None, "executor", "tryout_result", report)
            return report, out.session_id or session

    async def learn(self, task_id: str, passed: bool, ctx: dict | None = None) -> None:
        """Level 2: score recalled lessons, then Reflect -> Update. Never fails the task."""
        if self._alone and not self._verify:
            return  # nobody checked the result, so it says nothing about the lessons
        retired = learning.score_recalled(self.store, task_id, passed)
        if retired:
            self.store.log(task_id, None, "harness", "auto_retire", {"lessons": retired})
        if not self.s.learn or self._alone:
            return
        phases = [e["phase"] for e in self.store.events(task_id)]
        if self._way == "direct" and passed and "takeover" not in phases and phases.count("probe_result") == 1:
            return  # right the first time: nothing to learn that is worth a Claude call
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
            refl = await self._timed(task_id, "claude", "reflect", self.orch.reflect(
                trace, learning.format_lessons(pool, self.store.checks("active"))))
            self.store.log(task_id, None, "orchestrator", "reflect", refl.model_dump(exclude={"ops"}))
            applied = learning.apply_updates(self.store, task_id, refl.ops, ctx=ctx or {"passed": passed})
            self.store.log(task_id, None, "orchestrator", "update", {
                "ops": [op.model_dump() for op in refl.ops], "applied": applied,
            })
        except Exception as e:
            self.store.log(task_id, None, "harness", "error", {"error": f"learning failed: {type(e).__name__}: {e}"})

    async def _ask(self, task_id, node, fn, *args, **kw):
        """One Claude call, retried a few times if it errors for a reason that may pass."""
        for i in range(self.s.claude_retries + 1):
            try:
                return await self._timed(task_id, "claude", fn.__name__, fn(*args, **kw))
            except Exception as e:
                if i >= self.s.claude_retries or limits.NO_RETRY.search(str(e)):
                    raise
                delay = self.s.retry_delay * 4 ** i
                self.store.log(task_id, node, "harness", "retry", {"error": f"{type(e).__name__}: {e}"[:1000], "delay": delay})
                await asyncio.sleep(delay)

    # --- what the harness sees for itself -----------------------------------------
    async def _baseline(self, task_id, node, cwd):
        """The folder as it was when this step (or, with node '', the task) began, also after a resume."""
        if not cwd:
            return None
        snap = self.store.load_snapshot(task_id, node)
        if snap is None:
            snap = await asyncio.to_thread(checklib.snapshot, cwd)
            self.store.save_snapshot(task_id, node, snap)
        return snap

    async def _run_verify(self, task_id, node, cwd, attempt, blocking=True) -> tuple[bool, str]:
        code, out = await self._timed(task_id, "verify", "verify",
                                      evidence.run_command(self._verify, cwd, self.s.verify_timeout))
        out = out.strip()
        if len(out) > 6000:
            out = out[:1500] + "\n[...]\n" + out[-4500:]
        how = "timed out" if code is None else f"exit code {code}"
        text = f"The harness ran `{self._verify}` in the working folder: {how}\n{out}"
        self.store.log(task_id, node, "harness", "verify", {
            "attempt": attempt, "command": self._verify, "passed": code == 0, "exit": code, "output": out,
            "feedback": text if blocking and code != 0 else ""})  # feedback = it went back to the executor
        return code == 0, text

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
        feedback = "" if passed else checklib.feedback(results)
        self.store.log(task_id, node, "harness", "gate", {
            "attempt": attempt, "stage": "probe" if attempt is not None else "final", "passed": passed,
            "changed": files[:50], "results": [r.as_dict() for r in results], "feedback": feedback,
        })
        return passed, feedback

    # --- the recursion --------------------------------------------------------------
    async def _solve(self, task_id, parent_id, goal, context, depth, cwd, node: dict | None = None,
                     preset: Proposal | None = None) -> NodeResult:
        """Solve one goal. `node` is its row if a resumed task had already started it;
        `preset` is a ready-made proposal (repairs), so Claude isn't asked to plan it."""
        if node is not None and node["status"] != "running":
            return NodeResult(node["goal"], node["result"] or "", node["status"] == "succeeded")
        past = self._events(task_id, node["id"]) if node else []
        nid = node["id"] if node else self.store.create_node(task_id, parent_id, depth, goal)
        repair = preset is not None or bool(node and node["kind"] == "repair")

        if depth == 0 and self._way == "direct":
            took = next((e["payload"] for e in past if e["phase"] == "takeover"), None)
            if took is None:
                try:
                    res = await self._go_direct(task_id, nid, goal, cwd, past)
                    self.store.finish_node(nid, "succeeded" if res.passed else "failed", res.result)
                    return res
                except TakeOver as t:
                    took = t.payload
                    self.store.log(task_id, nid, "harness", "takeover", took)
            past = _since_takeover(self._events(task_id, nid))
            context = _direct_context(took)

        proposal = next((Proposal.model_validate(e["payload"]) for e in reversed(past) if e["phase"] == "propose"), None)
        ask = depth == 0 and self._questions != "off" and self._way != "direct"  # by then the work has begun
        if proposal is None:
            if self._alone:
                proposal = self._direct(task_id, nid, goal, cwd)
            else:
                proposal = preset or await self._propose(task_id, nid, goal, context, depth, cwd, ask)
            # log first: a node whose kind is set always has its proposal in the log
            self.store.log(task_id, nid, "harness" if preset or self._alone else "orchestrator", "propose", proposal.model_dump())
        if ask:
            goal, proposal = await self._settle(task_id, nid, goal, context, cwd, proposal)
        if node is None or node["kind"] is None or (depth == 0 and self._way == "direct"):
            self.store.set_node_kind(nid, "repair" if preset else proposal.kind)

        if proposal.kind == "atomic":
            res = await self._probe(task_id, nid, goal, proposal, cwd, whole_task=depth == 0 or repair)
        else:
            res = await self._split(task_id, nid, goal, proposal, depth, cwd, past, context)
        self.store.finish_node(nid, "succeeded" if res.passed else "failed", res.result)
        return res

    async def _go_direct(self, task_id, node, goal, cwd, past) -> NodeResult:
        """The whole goal straight to Antigravity, judged by the verify command. Raises TakeOver if Claude has to step in."""
        first = next((Proposal.model_validate(e["payload"]) for e in past if e["phase"] == "propose"), None)
        if first is None:
            first = self._direct(task_id, node, goal, cwd)
            self.store.log(task_id, node, "harness", "propose", first.model_dump())
        self.store.set_node_kind(node, "atomic")
        if not any(e["phase"] == "precheck" for e in past):
            # did it pass before anybody did anything? Then passing afterwards says little
            await self._restore_point(task_id, cwd)
            code, out = await self._timed(task_id, "verify", "verify",
                                          evidence.run_command(self._verify, cwd, self.s.verify_timeout))
            self.store.log(task_id, node, "harness", "precheck", {
                "command": self._verify, "passed": code == 0, "exit": code, "output": out.strip()[-3000:]})
        return await self._probe(task_id, node, goal, first, cwd, whole_task=True, direct=True)

    def _doubts(self, task_id, node, ev, size) -> dict:
        """The verify command passed. Is that proof enough, or should Claude look? Returns the `review` event."""
        before = next(e["payload"] for e in self._events(task_id, node) if e["phase"] == "precheck")
        changed = ev["added"] + ev["modified"] + ev["deleted"]
        touched = evidence.judges(changed, self._verify)
        why = "tests_changed" if touched else "passed_before" if before["passed"] else \
            "nothing_changed" if not changed else "big_folder" if size >= checklib.MAX_FILES else ""
        return {"needed": bool(why), "why": why, "files": touched[:50]}

    async def _settle(self, task_id, node, goal, context, cwd, proposal) -> tuple[str, Proposal]:
        """Get Claude's questions about the task answered before any work starts.
        Returns the goal with the decisions added, and the plan that fits them."""
        past = self._events(task_id, node)
        asked = next((e["payload"]["questions"] for e in past if e["phase"] == "propose" and e["payload"].get("questions")), None)
        if not asked:
            return goal, proposal
        given = next((e for e in past if e["phase"] == "answers"), None)
        if given is None:
            if self._questions == "ask":
                raise NeedsAnswers
            answers = answer(asked, None)
            self.store.log(task_id, node, "harness", "answers", answers)
        else:
            answers = given["payload"]
        self._decisions = _decisions(answers)
        goal = f"{goal}\n\n{self._decisions}"
        planned_after = given is not None and any(e["phase"] == "propose" and e["id"] > given["id"] for e in past)
        if answers["changed"] and not planned_after:  # the plan was made for the suggested answers
            proposal = await self._propose(task_id, node, goal, context, 0, cwd)
            self.store.log(task_id, node, "orchestrator", "propose", proposal.model_dump())
        return goal, proposal

    def _with_decisions(self, goal: str) -> str:
        return goal if not self._decisions or self._decisions in goal else f"{goal}\n\n{self._decisions}"

    def _events(self, task_id, node) -> list[dict]:
        return [e for e in self.store.events(task_id) if e["node_id"] == node]

    def _direct(self, task_id, node, goal, cwd) -> Proposal:
        """The whole task as one step in the user's own words, for whoever does it alone or first."""
        text, lessons = goal, self._recall(task_id, node, goal, cwd, direct=True)
        if lessons:
            text += f"\n\nLessons from past tasks. Follow the ones that fit:\n{lessons}"
        if self._verify:
            text += f"\n\nWhen you are done, `{self._verify}` is run in the working folder; it must exit 0."
        if not cwd:
            text += "\n\nThere is no working folder: give the whole result in your answer."
        return Proposal(approach="", kind="atomic", instructions=text, success_criteria=[], subgoals=[])

    def _recall(self, task_id, node, goal, cwd, direct=False) -> str:
        """Level 2 feeding Level 1: the lessons and automatic checks that fit this goal, as text."""
        recalled = learning.recall(self.store, goal, self.s.recall_limit)
        if recalled:
            for les in recalled:
                self.store.record_lesson_use(task_id, les["id"])
            self.store.log(task_id, node, "harness", "recall",
                           {"lessons": [{"id": x["id"], "text": x["text"]} for x in recalled]})
        lessons = learning.format_lessons(recalled)
        enforced = checklib.applicable(self.store.checks("active"), self._goal, cwd)
        if enforced:
            lessons += ("\n" if lessons else "") + (
                "These rules are enforced by automatic checks after every executor run"
                + (":\n" if direct or self._alone else "; include them in executor instructions:\n") + checklib.describe(enforced))
        return lessons

    async def _propose(self, task_id, node, goal, context, depth, cwd, ask=False) -> Proposal:
        lessons = self._recall(task_id, node, goal, cwd)
        if self._verify:
            context += (f"\nWhen the whole task is done, the harness runs `{self._verify}` in the working folder; "
                        "it must exit 0.")
        if self._decisions and depth > 0:
            context += f"\n{self._decisions}"
        docs: list[briefing.Document] = []
        folder = await asyncio.to_thread(briefing.overview, cwd, docs)
        read = briefing.reading(docs)
        if read and not any(e["phase"] == "briefing" and e["payload"]["files"] == read for e in self.store.events(task_id)):
            self.store.log(task_id, None, "harness", "briefing", {"files": read})
        if folder:
            context += f"\n\n{folder}"
        return await self._ask(task_id, node, self.orch.propose, goal, context, depth, self.s.max_depth,
                               self.s.max_subtasks, lessons=lessons, **({"ask": True} if ask else {}))

    async def _split(self, task_id, node, goal, proposal, depth, cwd, past, context="") -> NodeResult:
        """Recurse into the sub-goals, replanning when one fails, then Compose."""
        # What a resumed task already did, taken in order. Empty for a fresh one.
        old_nodes = [n for n in self.store.nodes(task_id) if n["parent_id"] == node and n["kind"] != "repair"]
        old_replans = [Replan.model_validate(e["payload"]) for e in past if e["phase"] == "replan"]
        old_composes = [Composition.model_validate(e["payload"]) for e in past if e["phase"] == "compose"]

        children: list[NodeResult] = []
        plan, new_plans = list(proposal.subgoals), 0

        async def replan(problem) -> Replan:
            nonlocal new_plans
            can_replace = new_plans < self.s.max_replans
            if old_replans:
                d = old_replans.pop(0)
            else:
                d = await self._ask(task_id, node, self.orch.replan, goal, proposal.approach,
                                    [(c.goal, c.result, c.passed) for c in children], problem, plan,
                                    self.s.max_subtasks, can_replace)
                d.subgoals = [g for g in d.subgoals if g.strip()][: self.s.max_subtasks] if d.action == "replace" else []
                if d.action == "replace" and not can_replace:
                    d.action, d.subgoals = "stop", []
                elif d.action == "replace" and not d.subgoals:
                    d.action = "continue"
                self.store.log(task_id, node, "orchestrator", "replan", {"problem": problem[:3000], **d.model_dump()})
            new_plans += d.action == "replace"
            return d

        while True:
            stopped = gave_up = False
            while plan:
                sub = plan.pop(0)
                sub_context = (f"{context}\n\n" if context else "") + f"Parent goal: {goal}\nApproach: {proposal.approach}\n"
                if children:
                    sub_context += ("Earlier sub-goal results (the executor hasn't seen these; put what it needs into its "
                                    f"instructions):\n{briefing.handover(self.store, task_id, node, children)}")
                res = await self._solve(task_id, node, sub, sub_context, depth + 1, cwd,
                                        node=old_nodes.pop(0) if old_nodes else None)
                children.append(res)
                if res.passed or not (plan or new_plans < self.s.max_replans):
                    continue
                d = await replan(f"This sub-goal failed: {res.goal}\n{res.result}")
                if d.action == "replace":
                    plan = list(d.subgoals)
                elif d.action == "stop":
                    children += [NodeResult(g, f"Not attempted. {d.reason}", False) for g in plan]
                    plan, stopped = [], True
                else:
                    gave_up = not plan  # it was the last one, and Claude has no better idea

            if old_composes:
                comp = old_composes.pop(0)
            else:
                comp = await self._ask(task_id, node, self.orch.compose, goal, [(c.goal, c.result, c.passed) for c in children])
                if stopped:
                    comp.passed = False
                self.store.log(task_id, node, "orchestrator", "compose", comp.model_dump())
            if comp.passed or stopped or gave_up or new_plans >= self.s.max_replans:
                break
            d = await replan(f"All sub-goals were tried, but the parent goal is not met yet.\n{comp.gaps or comp.result}")
            if d.action != "replace":
                break
            plan = list(d.subgoals)
        return NodeResult(goal, comp.result, comp.passed)

    def _probe_state(self, task_id, node) -> ProbeState:
        st = ProbeState()
        for e in _since_takeover(self._events(task_id, node)):
            p = e["payload"]
            if e["phase"] == "probe_send":
                st.interrupted = True
            elif e["phase"] == "probe_result":
                st.interrupted = False
                st.session_id = p["session_id"]
                if p["is_error"]:  # not the step's fault: doesn't use up an attempt
                    st.session_id, st.feedback = None, _after_error(p["output"], st.feedback)
                else:
                    st.attempts += 1
                    st.pending = ExecResult(p["output"], p["session_id"])
            elif e["phase"] in ("gate", "verify", "check") and st.pending:
                st.reviewed = st.reviewed or e["phase"] == "check"
                if e["phase"] == "check" and p["passed"]:
                    st.passed = p["summary"] or st.pending.output
                elif not p["passed"] and (e["phase"] != "verify" or p["feedback"]):
                    st.feedback = p["feedback"] or _FALLBACK
                    st.summary = (p["summary"] or st.pending.output) if e["phase"] == "check" else \
                        f"{st.pending.output[:1000]}\n\n{st.feedback}"
                    st.pending = None
        return st

    async def _probe(self, task_id, node, goal, proposal, cwd, whole_task=False, direct=False) -> NodeResult:
        log = lambda actor, phase, payload: self.store.log(task_id, node, actor, phase, payload)  # noqa: E731
        # when this one step is the whole task, "final" checks can run here too, with retries
        stages = ("probe", "final") if whole_task else ("probe",)
        st = self._probe_state(task_id, node)
        if st.passed is not None:
            return NodeResult(goal, st.passed, True)
        before = await self._baseline(task_id, node, cwd)
        fresh = not (st.attempts or st.interrupted or st.feedback
                     or any(e["phase"] == "takeover" for e in self._events(task_id, node)))  # else the files may already have changed
        texts = await asyncio.to_thread(evidence.read_texts, cwd, before) if before and fresh else {}
        errors = 0

        async def take_over(why, problem):
            after = await asyncio.to_thread(checklib.snapshot, cwd)
            raise TakeOver({"why": why, "problem": problem, "files": checklib.changed(before, after)[:100],
                            "report": st.pending.output.split("\n---\n[agy-bridge]")[0].strip()[:3000] if st.pending else ""})

        def failed(feedback, summary):
            st.feedback, st.summary, st.pending = feedback, summary, None

        while True:
            if st.pending is None:
                if st.attempts >= self.s.max_attempts:
                    if direct and not st.reviewed:  # it can't satisfy the automatic checks by itself
                        await take_over("checks", st.feedback)
                    return NodeResult(goal, st.summary, False)
                out = await self._execute(task_id, log, st, proposal, cwd)
                if out.is_error:
                    if direct and not st.reviewed and _TIMED_OUT.search(out.output):  # too much for one run
                        await take_over("timeout", out.output[:1000])
                    errors += 1
                    if errors >= MAX_EXEC_ERRORS:
                        raise ExecutorUnavailable(f"{'Claude' if self._alone == 'claude' else 'Antigravity'} failed {errors} times in a row: {out.output[:500]}")
                    continue
                errors = 0
            out, attempt = st.pending, st.attempts

            gate = await self._gate(task_id, node, cwd, before, stages, attempt)
            if gate is not None and not gate[0]:
                # a known rule is broken: back to the executor without asking Claude
                failed(gate[1], f"{out.output[:1000]}\n\n{gate[1]}")
                continue

            seen, changed = [], []
            if before is not None:
                after = await asyncio.to_thread(checklib.snapshot, cwd)
                ev = await asyncio.to_thread(evidence.collect, cwd, before, after, texts)
                log("harness", "evidence", {"attempt": attempt, **ev})
                seen.append(ev["text"])
                changed = ev["added"] + ev["modified"]
            if gate is not None:
                seen.append("All automatic checks passed on the changed files.")
            if self._verify:
                ok, text = await self._run_verify(task_id, node, cwd, attempt, blocking=whole_task)
                if direct and not ok and not st.reviewed:
                    await take_over("verify", text)
                if whole_task and not ok:
                    failed(text, f"{out.output[:1000]}\n\n{text}")
                    continue
                seen.append(text + ("" if whole_task else "\n(This command is for the whole task. While other parts are "
                                    "unfinished it may fail for reasons outside this goal.)"))

            if self._alone:  # the checks above are all there is
                report = out.output.split("\n---\n[agy-bridge]")[0].strip()
                log("harness", "check", {"attempt": attempt, "passed": True, "summary": report, "feedback": "",
                                         "unchecked": not self._verify})
                return NodeResult(goal, report, True)

            if direct and not st.reviewed:
                doubt = self._doubts(task_id, node, ev, len(after))
                log("harness", "review", {"attempt": attempt, **doubt})
                if not doubt["needed"]:
                    report = out.output.split("\n---\n[agy-bridge]")[0].strip()
                    log("harness", "check", {"attempt": attempt, "passed": True, "summary": report, "feedback": "",
                                             "unchecked": False})
                    return NodeResult(goal, report, True)
                seen.append(_DOUBTS[doubt["why"]].format(files=", ".join(doubt["files"])))

            links = pages = None
            if self.s.check_sources and proposal.needs_sources:
                links = await asyncio.to_thread(sources.collect, out.output, cwd, changed, texts)
                pages = await sources.open_all(links, self._pages)
                if not links:
                    seen.append("The answer cites no web pages.")
            extra = {"sources": sources.for_claude(links, pages)} if links else {}
            check = await self._ask(task_id, node, self.orch.check, goal, proposal, out.output,
                                    evidence="\n\n".join(seen), **extra)
            if check.show_files and not check.passed and changed:
                # the evidence was cut for length: show the rest once, which is far cheaper than another run
                names, text = await asyncio.to_thread(evidence.whole, cwd, changed, check.show_files)
                if names:
                    log("harness", "show_files", {"attempt": attempt, "files": names})
                    seen.append(text)
                    check = await self._ask(task_id, node, self.orch.check, goal, proposal, out.output,
                                            evidence="\n\n".join(seen), **extra)
            if links:
                claims = sources.settle([c.model_dump() for c in getattr(check, "claims", [])], pages)
                log("harness", "sources", {"attempt": attempt, "claims": claims, "pages": [
                    {"url": p.url, "title": p.title, "state": p.state, "note": p.note} for p in pages]})
                check = Check(passed=check.passed, summary=check.summary, feedback=check.feedback)
                wrong = sources.feedback(claims)
                if wrong:  # whatever Claude decided overall
                    check.feedback = wrong if check.passed else f"{check.feedback}\n\n{wrong}".strip()
                    check.passed = False
            log("orchestrator", "check", {"attempt": attempt, **check.model_dump(exclude={"show_files"})})
            if check.passed:
                return NodeResult(goal, check.summary or out.output, True)
            st.reviewed = True
            failed(check.feedback or _FALLBACK, check.summary or out.output)

    async def _restore_point(self, task_id, cwd) -> None:
        """Save the folder before the task's first executor run. Without one the work goes on, and the log says so."""
        if not cwd or not self.s.restore_points or self._goal.startswith("[practice: "):
            return
        if any(e["phase"] in ("restore_point", "probe_send") for e in self.store.events(task_id)):
            return
        self.store.log(task_id, None, "harness", "restore_point",
                       await asyncio.to_thread(restore.save_start, self.store, task_id, cwd))

    async def _execute(self, task_id, log, st: ProbeState, proposal, cwd) -> ExecResult:
        """One executor run: a follow-up in the same session if there is one, else a fresh run."""
        attempt = st.attempts + 1
        await self._restore_point(task_id, cwd)
        if st.interrupted:  # we never heard back, so the old session can't be trusted to be idle
            st.session_id = None
            st.feedback = _after_error("the run was interrupted", st.feedback)
        if st.session_id and st.feedback:
            log("harness", "probe_send", {"attempt": attempt, "follow_up": st.feedback})
            out = await self._timed(task_id, self._worker, "work", self.exec.follow_up(st.session_id, st.feedback, cwd))
        else:
            prompt = proposal.instructions + briefing.criteria(proposal.success_criteria)
            if st.feedback:
                prompt += f"\n\nA previous attempt fell short. Feedback:\n{st.feedback}"
            log("harness", "probe_send", {"attempt": attempt, "prompt": prompt})
            out = await self._timed(task_id, self._worker, "work", self.exec.run(prompt, cwd))
        session_id = out.session_id or st.session_id
        log("executor", "probe_result", {
            "attempt": attempt, "output": out.output, "session_id": session_id, "is_error": out.is_error,
        })
        st.interrupted = False
        if out.is_error:
            st.session_id, st.feedback = None, _after_error(out.output, st.feedback)
        else:
            st.session_id, st.attempts, st.pending = session_id, attempt, out
        return out


# Why a passing verify command isn't enough by itself, as Claude reads it
_DOUBTS = {
    "tests_changed": "The executor worked straight from the user's words, without a plan. It changed files that decide "
                     "whether that command passes: {files}. So passing is its own mark on its own work. Judge whether the "
                     "goal is really met, and whether any test was weakened, skipped or made to fit.",
    "passed_before": "The executor worked straight from the user's words, without a plan. That command already passed "
                     "before the work began, so passing only shows that nothing broke. Judge from the changes whether the "
                     "goal itself is met.",
    "nothing_changed": "The command failed before the run and passes now, but no file in the folder changed. Judge whether "
                       "the goal is really met.",
    "big_folder": "The folder has too many files to list them all, so changes to the tests can't be ruled out.",
}


def _since_takeover(events: list[dict]) -> list[dict]:
    """A step's events since Claude took it over from a direct attempt, or all of them."""
    at = max((i for i, e in enumerate(events) if e["phase"] == "takeover"), default=-1)
    return events[at + 1:]


def _direct_context(took: dict) -> str:
    """What Claude should know when it plans after a direct attempt."""
    return ("The executor has already tried this goal once, straight from the user's words and without a plan, and fell "
            "short. Its work is still in the working folder. Find out why it fell short and plan how to finish from there; "
            "start over only if the approach is wrong, and don't weaken tests to make them pass.\n"
            + ("It ran out of time, so consider splitting the goal.\n" if took["why"] == "timeout" else "")
            + f"WHAT WENT WRONG:\n{took['problem']}\n"
            + f"FILES CHANGED SO FAR: {', '.join(took['files']) or 'none'}\n"
            + (f"THE EXECUTOR'S OWN REPORT (a claim, not proof):\n{took['report']}\n" if took["report"] else ""))


_FALLBACK = "The result did not meet the success criteria. Try again."
_ERROR_NOTE = "The last run ended without a result"


def _after_error(error: str, feedback: str) -> str:
    """Feedback for the run after one that errored. Keeps earlier feedback, and never stacks up."""
    earlier = "" if feedback.startswith(_ERROR_NOTE) else feedback
    if feedback.startswith(_ERROR_NOTE) and "\n\nEarlier feedback:\n" in feedback:
        earlier = feedback.split("\n\nEarlier feedback:\n", 1)[1]
    return (f"{_ERROR_NOTE} ({error[:300]}). It may have left partial work in the working folder: look at what is "
            "there first, then finish the job." + (f"\n\nEarlier feedback:\n{earlier}" if earlier else ""))


def _decisions(answers: dict) -> str:
    return "Decisions for this task:\n" + "\n".join(f"- {a['question']} {a['answer']}" for a in answers["answers"])


def team_unavailable(error: Exception) -> bool:
    """Claude or Antigravity can't work now (a usage limit, a login), so the next task would end the same way."""
    return isinstance(error, ExecutorUnavailable) or bool(limits.NO_RETRY.search(str(error)))


def answer(questions: list[dict], given: list[str] | None) -> dict:
    """The `answers` event: one answer per question, the suggested one where none was given."""
    given = [(g or "").strip()[:2000] for g in given or []] + [""] * len(questions)
    answers = [{"question": q["question"], "answer": g or q["suggested"]} for q, g in zip(questions, given)]
    return {"answers": answers, "assumed": not any(given),
            "changed": any(a["answer"] != q["suggested"] for a, q in zip(answers, questions))}


def open_questions(store: Store, task_id: str) -> list[dict]:
    """What a waiting task wants to know: [{question, options, suggested}]."""
    if store.task(task_id)["status"] != "waiting":
        return []
    return next(e["payload"]["questions"] for e in reversed(store.events(task_id)) if e["phase"] == "propose")


def submit_answers(store: Store, task_id: str, given: list[str] | None) -> None:
    """Answer a waiting task (None or blanks: take the suggestions) and claim it, ready for resume_task."""
    task = store.task(task_id)
    if not task:
        raise CannotResume(f"No task {task_id}")
    questions = open_questions(store, task_id)
    if task["cwd"] and not os.path.isdir(task["cwd"]):
        raise CannotResume(f"The task's working folder is gone: {task['cwd']}")
    if not questions or not _claim(store, task_id, status="waiting"):
        raise CannotResume("This task isn't waiting for answers.")
    node = next(n["id"] for n in store.nodes(task_id) if n["parent_id"] is None)
    # `assumed` means nobody was asked; here the user chose, even if they chose the suggestions
    store.log(task_id, node, "harness", "answers", {**answer(questions, given), "assumed": False})


def pause_orphans(store: Store) -> None:
    """Pause tasks whose process died without a chance to do it, so they can be resumed."""
    for tid in store.orphans():
        pause(store, tid, Orphaned())


def _claim(store: Store, task_id: str, **kw) -> bool:
    try:
        return store.claim_paused(task_id, **kw)
    except FolderBusy as e:
        raise CannotResume(str(e))


def claim(store: Store, task_id: str, force: bool = False) -> dict:
    """Take a paused task for resuming. Raises CannotResume with a readable reason."""
    pause_orphans(store)
    task = store.task(task_id)
    if not task:
        raise CannotResume(f"No task {task_id}")
    if task["cwd"] and not os.path.isdir(task["cwd"]):
        raise CannotResume(f"The task's working folder is gone: {task['cwd']}")
    if restore.is_undone(store, task_id):
        raise CannotResume("This task's changes were undone. Bring them back before you resume it.")
    if not _claim(store, task_id, force=force):
        if task["status"] == "running":
            raise CannotResume("The task is marked as running. If the window or computer running it was closed, take it "
                               f"over with: harness resume {task_id} --force")
        if task["status"] == "waiting":
            raise CannotResume("The task is waiting for your answers. Answer them on the dashboard, or with: "
                               f"harness answer {task_id}")
        raise CannotResume(f"Only a paused task can be resumed; this one is {task['status']}.")
    return task


def pause(store: Store, task_id: str, error: BaseException) -> None:
    if isinstance(error, (asyncio.CancelledError, KeyboardInterrupt)):
        why = "stopped by hand or by the dashboard closing"
    elif isinstance(error, Orphaned):
        why = "the window or computer running it was closed"
    elif _SIGN_IN.search(str(error)):
        why = f"Claude isn't signed in. Run `claude` in a terminal, sign in with /login, then resume. ({error})"
    elif type(error) is RuntimeError:  # our own errors, already written for a person
        why = str(error)
    else:
        why = f"{type(error).__name__}: {error}"
    # a practice task belongs to a round that has moved on; carrying on later would do nothing for its score
    task = store.task(task_id)
    at = None if task["goal"].startswith("[practice: ") or not isinstance(error, Exception) \
        else limits.resume_at(str(error), time.time())
    store.log(task_id, None, "harness", "paused", {"error": why, "limit_over_at": at})
    store.finish_task(task_id, "paused", f"Paused: {why}\n\nFinished steps are kept. Carry on with: harness resume {task_id}")
    if task["options"].get("auto_resume"):  # using up fresh allowance is for the user to decide
        store.set_resume_at(task_id, at)
