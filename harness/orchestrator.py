"""The orchestrator: Claude's "brain" for each phase of Propose -> Probe -> Compose.

Each phase is one Claude call that returns a validated Pydantic object
(structured outputs), so the loop never has to parse free text.
"""

from __future__ import annotations

from typing import Literal, Protocol

import anthropic
from pydantic import BaseModel, Field

from .config import Settings


# --- what Claude returns for each phase --------------------------------------
class Proposal(BaseModel):
    approach: str = Field(description="One or two sentences on how to tackle the goal.")
    kind: Literal["atomic", "split"] = Field(
        description="'atomic' if one executor run can do it and the result can be checked; "
        "'split' if it should be broken into smaller sub-goals first."
    )
    instructions: str = Field(
        description="For 'atomic': the complete, self-contained prompt for the executor. "
        "For 'split': empty string."
    )
    success_criteria: list[str] = Field(description="Concrete checks that show the goal is done.")
    subgoals: list[str] = Field(
        description="For 'split': ordered sub-goals, each self-contained. For 'atomic': empty list."
    )


class Check(BaseModel):
    passed: bool = Field(description="True only if every success criterion is clearly met.")
    summary: str = Field(description="What the executor actually achieved, in a few sentences.")
    feedback: str = Field(description="If not passed: exactly what to fix or try next. Else empty.")


class Composition(BaseModel):
    passed: bool = Field(description="True if the sub-results together achieve the parent goal.")
    result: str = Field(description="The combined result for the parent goal.")
    gaps: str = Field(description="What is still missing, if anything. Else empty.")


# --- interface the loop depends on (lets tests swap in a fake) ---------------
class Orchestrator(Protocol):
    async def propose(self, goal: str, context: str, depth: int, max_depth: int, max_subtasks: int) -> Proposal: ...
    async def check(self, goal: str, proposal: Proposal, output: str) -> Check: ...
    async def compose(self, goal: str, children: list[tuple[str, str, bool]]) -> Composition: ...


SYSTEM = """You are the orchestrator of a two-agent team. You plan and judge; an executor \
agent (Antigravity, with shell, file and web access in the working directory) does the hands-on work.

You run a recursive loop: Propose -> Probe -> Compose.
- Propose: decide whether a goal is atomic (one executor run, checkable) or should be split.
- Probe: the executor attempts an atomic goal; you check its output against the success criteria.
- Compose: you combine the results of sub-goals into the result for their parent.

Prefer atomic when a single focused executor run can plausibly do the job. Split only when \
the goal has clearly separable parts. Executor prompts must be self-contained: the executor \
does not see this conversation. Be strict when checking: pass only on evidence in the output."""


class ClaudeOrchestrator:
    def __init__(self, settings: Settings, client: anthropic.AsyncAnthropic | None = None):
        self.s = settings
        self.client = client or anthropic.AsyncAnthropic()

    async def _ask(self, prompt: str, schema: type[BaseModel]):
        response = await self.client.beta.messages.parse(
            model=self.s.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # retry on a fallback model if a safety classifier declines
            output_config={"effort": self.s.effort},
            output_format=schema,
            system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError(f"Claude declined this step: {response.stop_details}")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("Claude's answer was cut off (max_tokens)")
        return response.parsed_output

    async def propose(self, goal, context, depth, max_depth, max_subtasks) -> Proposal:
        can_split = depth < max_depth
        prompt = (
            f"GOAL:\n{goal}\n\n"
            + (f"CONTEXT (parent goal and earlier sibling results):\n{context}\n\n" if context else "")
            + f"Depth {depth} of max {max_depth}. "
            + (
                f"You may split into at most {max_subtasks} sub-goals."
                if can_split
                else "You are at max depth: you MUST choose 'atomic'."
            )
            + "\n\nPropose how to accomplish this goal."
        )
        p: Proposal = await self._ask(prompt, Proposal)
        if not can_split and p.kind == "split":  # enforce the depth limit regardless
            p.kind = "atomic"
            p.instructions = p.instructions or f"{goal}\n\nApproach: {p.approach}"
            p.subgoals = []
        p.subgoals = p.subgoals[:max_subtasks]
        return p

    async def check(self, goal, proposal, output) -> Check:
        criteria = "\n".join(f"- {c}" for c in proposal.success_criteria) or "- (none given)"
        prompt = (
            f"GOAL:\n{goal}\n\nSUCCESS CRITERIA:\n{criteria}\n\n"
            f"EXECUTOR OUTPUT:\n{output}\n\n"
            "Did the executor meet the goal? If not, say exactly what to fix."
        )
        return await self._ask(prompt, Check)

    async def compose(self, goal, children) -> Composition:
        parts = "\n\n".join(
            f"### Sub-goal {i + 1} ({'passed' if ok else 'FAILED'}): {g}\n{r}"
            for i, (g, r, ok) in enumerate(children)
        )
        prompt = (
            f"PARENT GOAL:\n{goal}\n\nSUB-GOAL RESULTS:\n{parts}\n\n"
            "Combine these into the result for the parent goal, and judge whether it is achieved."
        )
        return await self._ask(prompt, Composition)
