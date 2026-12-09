# Harness

A local, general-purpose agent harness. **Claude orchestrates, Antigravity executes**, and the team is meant to get better with every task.

It follows a two-level recursion:

- **Level 1, task-level recursion: Propose → Probe → Compose** (built, step 1)
  - **Propose:** Claude decides whether a goal is *atomic* (one executor run, checkable) or should be *split* into sub-goals.
  - **Probe:** Antigravity attempts an atomic goal through the agy-bridge MCP server. Claude checks the output against success criteria and, if it falls short, sends targeted feedback as a follow-up in the same Antigravity session. Up to `HARNESS_MAX_ATTEMPTS` tries.
  - **Compose:** for a split goal, each sub-goal is solved recursively (up to `HARNESS_MAX_DEPTH`), then Claude combines the results and judges whether the parent goal is met.
- **Level 2, cross-task recursion: Reflect → Update** (built, step 3)
  - **Recall:** before every Propose, the most relevant lessons from the playbook are handed to Claude, who passes the useful ones on to Antigravity.
  - **Reflect:** after a task finishes, Claude reads a compact trace of it (proposals, executor output, failed checks, retries) and notes what went well and what went wrong.
  - **Update:** in the same step Claude edits the playbook: *add* new lessons (max 3 per task), *reinforce* ones that proved right, *revise* ones that were half right, *retire* ones that misled.
  - A scoreboard sits on top of Claude's judgement: each recalled lesson counts a use, and a win if the task succeeded. Lessons with a success rate under 30% after 4 uses are retired automatically. You can also retire or restore any lesson by hand.

Every step is written to a local SQLite log (`harness.db`): tasks, the tree of goal nodes, and a timeline of events. The local dashboard and the learning loop are built on top of it.

## Roadmap

1. ✅ Core loop: Propose → Probe → Compose, with SQLite event log
2. ✅ Local dashboard: FastAPI + a page at `localhost` showing each task as a live tree and timeline
3. ✅ Learning loop: Reflect → Update, lessons fed into future Propose steps
4. ✅ Practice tasks + scorecard to show the team improving

## Setup

Requires Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

Credentials for Claude: set `ANTHROPIC_API_KEY`, or run `ant auth login` once (the SDK picks it up).

Point the harness at your agy-bridge MCP server, using the same command your MCP client config uses to start it:

```bash
export AGY_BRIDGE_COMMAND="node /path/to/agy-bridge/index.js"   # example; use your real command
```

## Usage

```bash
# Try it without Antigravity: the executor is faked, Claude is real
harness run "Outline a plan for a CLI that counts words in a file" --mock

# Real run: Antigravity works inside --cwd
harness run "Create word_count.py that counts words in a file, with a pytest test, and make the test pass" --cwd ~/scratch/demo

harness list              # recent tasks
harness show <task_id>    # the Propose/Probe/Compose tree with checks and executor output
harness lessons [--all]   # the team's playbook
harness practice run      # a graded practice round (add --only fizzbuzz,fix-median)
harness practice report   # the scorecard across rounds
harness serve             # dashboard at http://127.0.0.1:8765
```

## Dashboard

![Dashboard](docs/dashboard.png)

`harness serve` opens a local page that shows, for each task:

- **The goal tree:** every Propose → Probe → Compose node, whether Claude split it or ran it atomically, how many Antigravity runs it took, and whether it passed.
- **The timeline:** every step in order, colour-coded by who did it (Claude, Antigravity, or the harness), with the full prompts, outputs and check feedback behind "details". Click a goal in the tree to see only its steps.
- **A form to start a new task**, with an option to fake the executor.
- **The Lessons page:** the playbook, with how often each lesson was used, its success rate, how often reflections reinforced it, and its full history (added, used, revised, retired) linked back to tasks. Retire or restore lessons by hand.

![Lessons](docs/lessons.png)

It refreshes every second while a task is running, including tasks started with `harness run` in a terminal, since both use the same `harness.db`. Run them from the same folder, or set `HARNESS_DB`.

The server only listens on `127.0.0.1`. Because starting a task gives an agent shell access, the start endpoint also refuses requests from other websites and non-local hostnames.

## Practice rounds and the scorecard

Practice rounds answer the question "is the team actually getting better?".

- A **suite** is a folder of TOML files, one task each. The built-in one (`harness/practice_suite/`) has 3 coding tasks (build FizzBuzz, fix a median bug, unicode word counter) and 2 research tasks (Python concurrency guide, SQLite WAL vs rollback journal). Use your own with `--suite path/`.
- Each task runs in a **fresh folder** under `.harness/workspaces/<round>/<task>/`, seeded with the task's setup files.
- It is graded **objectively**, separately from Claude's own checks: a command such as `pytest` must exit 0, required files must exist, an answer file must mention key terms, and for research a separate Claude call grades the answer against a rubric.
- The **grade feeds the learning loop**. The reflection sees `OBJECTIVE GRADE: FAIL (team thought: pass)`, so overconfident checking becomes a lesson, and recalled lessons are scored on the real outcome.
- The **scorecard** (`harness practice report`, or the dashboard's Scorecard page) shows pass rate, executor runs per task, and "overconfident" counts per round, plus a task-by-round grid. Start a round from the dashboard too.

A suite task looks like this:

```toml
id = "fix-median"
category = "coding"
title = "Find and fix a bug"
goal = "The tests in tests/ are failing. Fix stats.py so all tests pass."

[grade]
command = "{python} -m pytest -q"   # {python} = the harness's own interpreter

[files]
"stats.py" = '''...'''
"tests/test_stats.py" = '''...'''
```

![Scorecard](docs/scorecard.png)

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `HARNESS_MODEL` | `claude-opus-5-5` | Orchestrator model |
| `HARNESS_EFFORT` | `high` | Claude effort: `low` … `max` |
| `HARNESS_MAX_DEPTH` | `2` | How many times a goal may be split |
| `HARNESS_MAX_ATTEMPTS` | `3` | Probe retries per atomic goal |
| `HARNESS_MAX_SUBTASKS` | `5` | Max sub-goals per split |
| `AGY_BRIDGE_COMMAND` | — | Command that starts the agy-bridge MCP server (stdio) |
| `AGY_MODEL` | — | Optional Antigravity model override |
| `HARNESS_LEARN` | `1` | Reflect and update the playbook after each task (`0` to turn off) |
| `HARNESS_RECALL_LIMIT` | `8` | Max lessons shown to Claude per Propose |
| `HARNESS_WORKSPACES` | `.harness/workspaces` | Where practice rounds create task folders |
| `HARNESS_GRADE_TIMEOUT` | `300` | Seconds a practice grading command may run |
| `HARNESS_DB` | `harness.db` | Where the event log lives |

## Code map

| File | What it does |
|---|---|
| `harness/loop.py` | The recursive Propose → Probe → Compose loop |
| `harness/learning.py` | Recall, trace building, Reflect → Update, lesson scoring |
| `harness/practice.py` | Practice suites, objective grading, rounds, scorecard |
| `harness/practice_suite/` | Built-in practice tasks |
| `harness/orchestrator.py` | Claude calls for each phase, returning validated Pydantic objects |
| `harness/executor.py` | `AgyBridgeExecutor` (MCP stdio client for agy-bridge) and `MockExecutor` |
| `harness/store.py` | SQLite schema and read/write helpers |
| `harness/server.py` | Dashboard API (FastAPI) |
| `harness/static/index.html` | Dashboard page (plain HTML/JS, no build step) |
| `harness/cli.py` | `harness run / list / show / serve` |

## Tests

```bash
pytest
```

Tests use a scripted fake orchestrator and a fake agy-bridge MCP server, so they cost nothing and need no API key.
