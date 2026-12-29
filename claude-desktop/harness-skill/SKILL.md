---
name: harness
description: Delegate coding or multi-step research to Wayne's local harness (Claude orchestrates, Antigravity executes) and use the team's learned lessons. Use when asked to hand work to the harness or team, run practice rounds, or check tasks, lessons or the scorecard.
---

# Working with the local harness

The `harness` MCP server on this computer runs a Propose → Probe → Compose loop:
Claude plans and checks, Antigravity does the work, and the team writes lessons after
every task. Use its tools instead of doing large jobs yourself in the chat.

## When to delegate

- Hand over work that changes files, needs several steps, or should be checked against
  success criteria: `start_task(goal, cwd)`.
- Keep quick questions, explanations and small edits in the chat.
- Write the goal so it can be checked: what "done" looks like, which files, which tests
  or commands prove it. Give `cwd` as an absolute Windows path to the project folder.
  Ask the user for the folder if you don't know it.

- If the user wants only one of them to do it, set `who="claude"` or `who="antigravity"`. There is no
  second opinion then, so say so when you report the result.

## Before planning

Call `find_lessons` with a few words about the job. Mention lessons that apply and
follow them when you plan or write the goal.

## While a task runs

- `start_task` returns at once with a task id and a dashboard link. Share the link.
- Tasks take minutes. Do not loop on `task_status`. Check it when the user asks, or once
  after a pause. Report the status, how many steps succeeded or failed and the result.
- If a task is `waiting`, put its `questions` to the user with the suggested answers, then call
  `answer_questions`. Don't pick for them, unless they said to go with the suggestions.
- If the user says the task should run without them (overnight, say), start with `unattended=true`. It also
  carries on by itself after a usage limit, which uses the new allowance, so don't set it on your own.
- If a task is `paused` (a usage limit, for example), say why and offer `resume_task`.
  Finished steps are kept.
- If a task failed, read `recent_events`, explain why in plain words, and offer one
  retry with a sharper goal.

## Lessons and practice

- `add_lesson` only for a rule the user states ("from now on, always ..."). Repeat
  the rule back before adding it.
- `retire_lesson` when the user says a lesson is wrong, or a task failed because of it.
- `add_check` when a rule keeps being broken and a program can check it: a pattern that
  must not appear in changed files (`forbid`), or a file that must exist (`require`).
  Pass a bad and a good example so the rule is tested before it is saved, link the
  lesson it enforces, and confirm the exact rule with the user first. `list_checks`
  shows how often each check caught something; `retire_check` stops one.
- `start_practice_round` runs the graded suite in the background. Afterwards,
  `scorecard` shows pass rate, executor runs, overconfidence and playbook size per round.
  Compare the last two rounds and point out tasks that flipped.

## When something is off

- "dashboard isn't running" or a timeout: ask the user to run `harness serve` in the
  Harness folder, or `harness doctor` to find what's missing.
- "AGY_BRIDGE_COMMAND is not set": Antigravity isn't configured; use
  `who="claude"` if the user agrees. `mock=true` only tests the plumbing and does no real work.
