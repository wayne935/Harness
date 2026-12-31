# Harness

> **At a glance** — A local agent harness where one AI plans and checks the work while another executes it, and the system keeps a playbook of lessons so later tasks go better.
>
> - **What I built:** a Propose → Probe → Compose task loop, a SQLite event log, a live FastAPI dashboard, a lesson-learning loop with a scoreboard, and an MCP server for Claude Desktop.
> - **Engineering quality:** Python 3.11+, 150+ automated tests (run with fake AI back ends, so no subscription is needed to test).
> - **Try the tests:** `pip install -e ".[dev]" pytest` then `pytest`.
> - Running real tasks needs a Claude subscription and the Antigravity CLI; setup is below.


A local, general-purpose agent harness. **Claude orchestrates, Antigravity executes**, and the team is meant to get better with every task.

It follows a two-level recursion. The names come from Google's [Harness²](https://github.com/google-research/harness2) ([paper](https://arxiv.org/abs/2610.14224)), but Level 1 works differently: Harness² edits the agent's own setup (prompts, tools, skills), reruns the same task with each version and merges the edits that helped. This project leaves the setup alone and splits the *task* into smaller, checkable goals. Only lessons and automatic checks carry over to later tasks.

- **Level 1, task-level recursion: Propose → Probe → Compose** (built, step 1)
  - **Propose:** Claude decides whether a goal is *atomic* (one executor run, checkable) or should be *split* into sub-goals.
  - **Probe:** Antigravity attempts an atomic goal through the agy-bridge MCP server. Claude checks the output against success criteria and, if it falls short, sends targeted feedback as a follow-up in the same Antigravity session. Up to `HARNESS_MAX_ATTEMPTS` tries.
  - **Briefing:** before Claude plans, the harness shows it the file names in the working folder, the project's rules (`AGENTS.md`, `GEMINI.md`, `CLAUDE.md`), its goals and trade-offs (see [Rules and goals](#rules-and-goals)) and the start of the README, plus what earlier steps found and which files they changed. Antigravity gets the success criteria along with its instructions.
  - **Evidence:** Claude doesn't have to take Antigravity's word for it. After every run the harness compares the working folder with how it was before the step, and gives Claude the list of added, modified and deleted files with diffs, plus the result of your **verify command** if you set one (see [Verify, pause and resume](#verify-pause-and-resume)).
  - **Sources:** when a step's facts need sources (research, comparisons), the harness opens the pages the answer cites and Claude judges each important statement against its page, so a link that opens but says something else is caught (see [Checking cited sources](#checking-cited-sources)).
  - **Trying it out:** before a task counts as done, a new session that didn't do the work opens the result and uses it, and leaves screenshots or output (see [Trying out the result](#trying-out-the-result)).
  - **Compose:** for a split goal, each sub-goal is solved recursively (up to `HARNESS_MAX_DEPTH`), then Claude combines the results and judges whether the parent goal is met.
  - **Replan and repair:** when a sub-goal fails, or Compose finds a gap, Claude decides whether to carry on, replace the remaining sub-goals, or stop. When the final checks fail on a split task, the problems go back to Antigravity as a repair step. Both are limited by `HARNESS_MAX_REPLANS`.
- **Level 2, cross-task recursion: Reflect → Update** (built, step 3)
  - **Recall:** before every Propose, the most relevant lessons from the playbook are handed to Claude, who passes the useful ones on to Antigravity.
  - **Reflect:** after a task finishes, Claude reads a compact trace of it (proposals, executor output, failed checks, retries) and notes what went well and what went wrong.
  - **Update:** in the same step Claude edits the playbook: *add* new lessons (max 3 per task), *reinforce* ones that proved right, *revise* ones that were half right, *retire* ones that misled.
  - A scoreboard sits on top of Claude's judgement: each recalled lesson counts a use, and a win if the task succeeded. Lessons with a success rate under 30% after 4 uses are retired automatically. You can also retire or restore any lesson by hand.
- **Automatic checks: lessons a program enforces** (phases 1 and 2 built)
  - A lesson is advice in words, so it only works if the agents remember it. A **check** is the same rule made mechanical. After every Antigravity run, the harness runs the checks that apply (a second or two, no Claude call). If one fails, the run goes straight back to Antigravity with the failure, and Claude only judges output that already passes the known rules. All checks run once more over the whole task at the end.
  - `forbid`: a regular expression must not appear in files the executor **added or changed** (old code elsewhere doesn't fail the task, a new copy of a bad pattern does). `require`: a file must exist, optionally mentioning some words or matching a pattern.
  - Each check can carry bad and good examples; it is rejected on adding unless it flags every bad one and none of the good ones.
  - Scope: `global`, or `project:<folder>` for one repo; `applies_when` keywords limit it to matching task goals. Each check counts how often it ran and how often it caught something.
  - **Promotion:** in Reflect, Claude can *promote* a lesson to a check when words alone didn't stop the mistake. The harness only accepts it with evidence: the lesson was recalled on this task and the task still failed or needed retries, or reflections confirmed it twice, or the team thought it passed but the objective grade said FAIL. The check must come with bad and good examples that it passes, and is replayed on this task's own changes: if the task passed, a check that would have failed it is refused. At most one promotion per task. Refused promotions and why show under "details" on the task's "updated playbook" step.
  - **Demotion:** Claude can *demote* a check that blocked good work (the lesson stays). Retiring a lesson, by hand, by Claude or automatically, retires its checks too.
  - You can also add checks by hand (`harness checks add`, or `add_check` from Claude Desktop). The Lessons page lists every check with its runs, catches and history.

Every step is written to a local SQLite log (`harness.db`): tasks, the tree of goal nodes, and a timeline of events. The local dashboard and the learning loop are built on top of it.

## Roadmap

1. ✅ Core loop: Propose → Probe → Compose, with SQLite event log
2. ✅ Local dashboard: FastAPI + a page at `localhost` showing each task as a live tree and timeline
3. ✅ Learning loop: Reflect → Update, lessons fed into future Propose steps
4. ✅ Practice tasks + scorecard to show the team improving
5. ✅ Use it from Claude Desktop: an MCP server and a Skill, so you can chat in Desktop and hand work to the team
6. Lessons into automatic checks: ✅ phase 1, the check engine and the gate after every executor run; ✅ phase 2, Reflect promotes recurring lessons into checks (and demotes bad ones); next, command checks with your approval and scorecard metrics

## Setup on Windows (Claude and Antigravity subscriptions)

This is the recommended setup: everything runs on your PC, Claude is used through your **Claude subscription** (Pro or Max) via the Claude Code CLI, and Antigravity through your **Antigravity subscription** via agy-bridge. No API key is needed.

All commands below are for **PowerShell**. Open it from the Start menu ("Windows PowerShell" or "Terminal"). You don't need admin rights.

### 1. Install Python and Git

Install **Python 3.11 or newer** (3.12 recommended) and **Git**:

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id Git.Git
```

Close and reopen PowerShell, then check:

```powershell
py -3.12 --version
git --version
```

If `winget` isn't available, use the installers from python.org (tick "Add python.exe to PATH") and git-scm.com.

### 2. Install Claude Code and log in with your subscription

The harness talks to Claude through the Claude Code CLI, which uses your subscription login.

```powershell
irm https://claude.ai/install.ps1 | iex
```

Close and reopen PowerShell, then log in:

```powershell
claude
```

The first start asks you to log in. Choose **Claude account with subscription** and finish the sign-in in your browser. (Inside Claude Code you can also type `/login` at any time.) Type `/exit` to leave. Check that it works without the interactive screen:

```powershell
claude -p "Say hi in three words"
```

Important: make sure **no `ANTHROPIC_API_KEY` is set**, or Claude Code may bill the API instead of your plan. The harness removes it for its own Claude calls, but you can check and clear it:

```powershell
$env:ANTHROPIC_API_KEY                                          # should print nothing
[Environment]::SetEnvironmentVariable("ANTHROPIC_API_KEY", $null, "User")   # removes a saved one
```

If `claude` isn't found, see Troubleshooting below.

### 3. Install Antigravity and agy-bridge

1. Install **Antigravity** and sign in with your Antigravity subscription account. Open it once and make sure it can run a task normally.
2. Install **agy-bridge** following its own instructions, and make sure it works from an MCP client you already use (for example Claude Desktop or Claude Code).
3. Find the command that starts it. Open the MCP config where agy-bridge is set up (for Claude Desktop, `%APPDATA%\Claude\claude_desktop_config.json`; for Claude Code, run `claude mcp list` or look in `.mcp.json`). You'll see something like:

   ```json
   "agy-bridge": { "command": "node", "args": ["C:\\Users\\you\\agy-bridge\\dist\\index.js"] }
   ```

   Write down the `command` and the `args`. You'll put them in `harness.toml` in step 5. The harness starts agy-bridge itself; you don't need to keep it running.

### 4. Get the harness

```powershell
cd $HOME
git clone https://github.com/wayne935/Harness.git
cd Harness
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

If `Activate.ps1` is blocked with "running scripts is disabled on this system", allow local scripts for your user once, then activate again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
.\.venv\Scripts\Activate.ps1
```

You'll see `(.venv)` at the start of the prompt. Each time you open a new PowerShell window, `cd $HOME\Harness` and run `.\.venv\Scripts\Activate.ps1` again.

### 5. Create harness.toml

```powershell
Copy-Item harness.toml.example harness.toml
notepad harness.toml
```

Set `agy_bridge_command` to the command followed by the args from step 3, as one list. Paths use **single quotes** (or doubled backslashes inside double quotes):

```toml
backend = "claude-code"
agy_bridge_command = ["node", 'C:\Users\you\agy-bridge\dist\index.js']
```

`harness.toml` is read from the folder you run `harness` in (the `Harness` folder). To keep it elsewhere, set `$env:HARNESS_CONFIG = "C:\path\to\harness.toml"`. It's in `.gitignore`, so your paths stay local.

### 6. Check everything with `harness doctor`

```powershell
harness doctor
```

It checks Python, your config, that Claude Code is installed and **answers a test question through your subscription**, and that agy-bridge starts and offers its `delegate` and `follow_up` tools. Fix any `[FAIL]` line it shows, then run it again. `harness doctor --quick` skips the Claude test call.

### 7. Run it

Open the dashboard in one PowerShell window:

```powershell
harness serve
```

Then go to http://127.0.0.1:8765 in your browser. Leave that window open (Ctrl+C stops it).

Click **Folder → Choose another folder…**, make a new one to try things in, type "Create word_count.py that counts words in a file, with a pytest test, and make the test pass" and press Enter. You can watch who has the work, answer Claude if it asks something, and stop at any time.

The same from the command line (`cd $HOME\Harness`, then `.\.venv\Scripts\Activate.ps1`):

```powershell
mkdir $HOME\scratch\demo -Force
harness run "Create word_count.py that counts words in a file, with a pytest test, and make the test pass" --cwd $HOME\scratch\demo
```

And a graded practice round, which gives you the team's first baseline on the Scorecard page:

```powershell
harness practice run --only fizzbuzz,fix-median    # two quick tasks first
harness practice run                               # the full suite (5 tasks)
harness practice report
```

You can watch all of these live on the dashboard, and start tasks and practice rounds from it too.

### Usage limits

With a subscription, every Claude step (Propose, each check, Compose, Reflect, research grading) is a Claude Code call that counts toward your plan's usage limits, and Antigravity runs count toward yours there. A full practice round makes dozens of Claude calls. To use less, pick a lower effort or Sonnet in the dashboard's **Settings**, give small tasks a verify command so they can go straight to Antigravity, and run a few practice tasks with `--only`.

### Troubleshooting

- **`claude` is not recognized:** close and reopen PowerShell. If it still fails, find it with `Get-Command claude` or look in `$HOME\.local\bin\claude.exe`, and set `claude_command = ['C:\Users\you\.local\bin\claude.exe']` in `harness.toml`.
- **Claude errors with "Not logged in" or "Invalid API key":** run `claude`, then `/login`, and choose your subscription account. Make sure `ANTHROPIC_API_KEY` is not set (step 2).
- **agy-bridge fails in `harness doctor`:** run the exact command from your `agy_bridge_command` in PowerShell. It should start and wait silently (Ctrl+C to stop). If it prints an error, fix that first. If the command is `npx` or `node`, make sure Node.js is installed (`winget install -e --id OpenJS.NodeJS.LTS`). Antigravity must be installed and signed in.
- **A run stops with a timeout:** raise `claude_timeout` or `agy_timeout` in `harness.toml`.
- **Strange characters in the terminal:** run `chcp 65001` once in that window, or use Windows Terminal.
- **`harness` is not recognized:** the virtual environment isn't active; run `.\.venv\Scripts\Activate.ps1` in the `Harness` folder.

## Use it from Claude Desktop

You can chat with Claude in the Claude Desktop app and let it hand work to the harness. Desktop gets a set of harness tools (an MCP server), and an optional Skill tells it when and how to use them. The harness still does the work its own way (Propose → Probe → Compose, then Reflect → Update), and everything shows up on the dashboard as usual.

| Tool | What it does |
|---|---|
| `start_task` | Starts a task in the background and returns its id and dashboard link at once |
| `task_status` | Status, step counts, recent events, the result and what the team learned |
| `answer_questions` | Answers the questions a waiting task asked, so the work starts |
| `resume_task` | Carries on with a paused task |
| `list_tasks` | Recent tasks |
| `find_lessons` | Lessons that fit a few words about the job |
| `add_lesson` / `retire_lesson` | Teach the team a rule, or retire (or restore) one |
| `list_checks` / `add_check` / `retire_check` | Rules enforced automatically after every executor run |
| `start_practice_round` / `scorecard` | Run the graded suite and read the results |
| `harness_info` | Checks the harness is up and shows its settings |

Why a task id and not the result: Claude Desktop gives up on any tool call after about 60 seconds, and tasks take minutes. So Claude starts a task, gives you the dashboard link, and checks on it when you ask.

### 1. Finish the Windows setup first

Steps 1 to 6 above, until `harness doctor` shows no `[FAIL]`. Desktop uses the same `harness.toml` and `harness.db`.

### 2. Add the harness to Claude Desktop

In Claude Desktop, open **Settings → Developer → Edit Config**. That opens `%APPDATA%\Claude\claude_desktop_config.json`, the file where agy-bridge already is. Add a `harness` entry inside `"mcpServers"`, next to the ones already there, with your own user name in both paths:

```json
{
  "mcpServers": {
    "harness": {
      "command": "C:\\Users\\you\\Harness\\.venv\\Scripts\\harness.exe",
      "args": ["mcp", "--home", "C:\\Users\\you\\Harness"]
    }
  }
}
```

(The same snippet is in `claude-desktop/claude_desktop_config.example.json`.) Backslashes are doubled in JSON. Save the file in Notepad (it must not have a BOM), then **quit Claude Desktop completely** from the tray icon and open it again. The tools menu in a new chat should list `harness`.

`--home` is the `Harness` folder: Desktop starts the server somewhere else, and this is where it finds `harness.toml` and `harness.db`.

### 3. The dashboard starts by itself

The tools talk to the dashboard (`harness serve`), so tasks keep running if you close Desktop and you can watch them at http://127.0.0.1:8765. If it isn't running, the first tool call starts it in the background (its log goes to `.harness\serve.log`). It keeps running after Desktop closes; to stop it, close it in Task Manager (a `python.exe` process), or run `harness serve` yourself in a window beforehand and press Ctrl+C there when you're done. To never start it automatically, add `"--no-autostart"` to `args`.

### 4. Add the Skill (optional, recommended)

The Skill in `claude-desktop/harness-skill/SKILL.md` teaches Claude when to delegate, to look up lessons first, and not to keep polling. To add it:

1. Zip the `harness-skill` folder (right-click it → **Send to → Compressed (zipped) folder**). The zip should hold the `harness-skill` folder itself.
2. In Claude Desktop, click **Plugins** in the sidebar (or open claude.ai/plugins), click **Add → Upload plugin**, and pick the zip. If your sidebar shows **Customize** instead, go to **Customize → Skills → + → Create skill → Upload a skill**.

Skills belong to your Claude account, so it works in Desktop and on claude.ai. Outside Desktop the harness tools aren't there, so the Skill has nothing to call.

### 5. Try it

In a new Desktop chat:

- "Use the harness to check it's running." (calls `harness_info`)
- "What lessons does the team have about Python tests?"
- "Hand this to the harness: in `C:\Users\you\scratch\wc`, write a CLI that counts words in a file, with pytest tests that pass." Then later: "How is that task going?"
- "Start a practice round with only fizzbuzz, then show me the scorecard when I ask."

Desktop chats and the harness's own Claude calls count toward the same subscription limits (see Usage limits above).

**If the harness tools don't show up:** check the JSON is valid (a missing comma is the usual cause), that the `harness.exe` path exists, and look at Desktop's MCP log in `%APPDATA%\Claude\logs\mcp-server-harness.log`. You can run the same command in PowerShell to see errors: `C:\Users\you\Harness\.venv\Scripts\harness.exe mcp --home C:\Users\you\Harness` (it waits silently when it works; Ctrl+C to stop).

## Setup on macOS or Linux

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp harness.toml.example harness.toml     # then set agy_bridge_command
claude                                   # log in with your subscription once (or use backend = "api")
harness doctor
```

### Using an API key instead of a subscription

Set `backend = "api"` in `harness.toml` (or `$env:HARNESS_BACKEND = "api"`) and set `ANTHROPIC_API_KEY`. Claude is then called through the Anthropic API, billed per token, with automatic fallback models. Claude Code is not needed in that case.

## Usage

Once set up (on Windows, in PowerShell with the venv active):

```bash
# Real run: Antigravity works inside --cwd
harness run "Create word_count.py that counts words in a file, with a pytest test, and make the test pass" --cwd ~/scratch/demo

harness list              # recent tasks
harness show <task_id>    # the Propose/Probe/Compose tree with checks and executor output
harness lessons [--all]   # the team's playbook
harness checks            # automatic checks, with how often each caught something

# Turn a rule into an automatic check (PowerShell: same commands, quotes as shown)
harness checks add forbid -m "Don't swallow errors with a bare except" --pattern "^\s*except\s*:" --glob "*.py" --bad "except:" --good "except ValueError:"
harness checks add require -m "Research answers go in answer.md with source links" --path answer.md --contains http --applies-when research
harness checks retire <check_id>
harness practice run      # a graded practice round (add --only fizzbuzz,fix-median)
harness practice report   # the scorecard across rounds
harness serve             # dashboard at http://127.0.0.1:8765
harness doctor            # check Claude, agy-bridge and your config
```

## Questions before the work starts

When a goal leaves something open that would change the result, Claude can ask up to 3 questions first, each with a suggested answer. Clear goals start at once.

- **On the dashboard**, the task waits, marked with a question mark, until you pick answers, write your own, or press **Go with the suggestions**. For work you leave running, tick **Don't wait for me** when you start it: Claude then uses its own suggestions, and the task shows which ones. The same tick lets the task carry on after a [usage limit](#verify-pause-and-resume).
- **In Claude Desktop**, the questions come with `task_status`, and `answer_questions` answers them. `start_task(unattended=true)` is the same as "Don't wait for me".
- **On the command line** it is off unless you ask for it:

```powershell
harness run "Export the orders" --cwd C:\work\app --questions ask                  # wait for answers
harness run "Export the orders" --cwd C:\work\app --questions assume --auto-resume  # leave it running
harness answer <task_id>                                               # Enter takes the suggested answer
```

Your answers go with every later step and are what the result is judged against. Nothing is executed while a task waits, and an answer different from the suggestion makes Claude plan again.

## Verify, pause and resume

```powershell
harness run "Add CSV export to the app" --cwd C:\work\app --verify "python -m pytest -q"
harness run --goal-file spec.md --cwd C:\work\app      # a long goal from a file
harness resume <task_id>                                # carry on with a paused task
harness resume <task_id> --force                        # ...still marked running although nothing runs it
```

- **Verify command:** the harness runs it in the working folder after each step and shows Claude the result. It must exit 0 at the end for the task to pass, whatever Claude thinks. When it fails, the output goes straight back to Antigravity. It is a shell command on your computer, so it only ever comes from you: the command line or the dashboard form. Claude Desktop can't set one, and the harness never runs a command an agent suggested.
- **Pause:** if Claude can't be reached (for example, a usage limit), if Antigravity errors twice in a row, or if you press Ctrl+C, the task becomes `paused` instead of failed. Short-lived Claude errors are retried first.
- **After a usage limit:** Claude's message says when the limit resets. A task started with **Don't wait for me** (or `--auto-resume`) carries on by itself a couple of minutes later, as long as `harness serve` is running and the computer is awake; after sleep it carries on when it wakes. This is off otherwise, because it uses up your new allowance. A paused task shows the time, and one click turns it on or off for that task. Antigravity limits and practice rounds don't resume by themselves; a practice round that hits a limit stops and isn't compared with full rounds.
- **Resume:** finished steps and decisions are read back from `harness.db`, so only the interrupted call is done again. Use the same folder. The dashboard has a Resume button.
- **One task per folder:** a task can't start or resume in a folder where another one is running, or in a folder inside it. Two tasks there would overwrite each other's files and be judged by each other's changes. This covers every window that uses the same `harness.db`. It doesn't stop you or another program from changing files; do that after the task.
- **Undo:** just before Antigravity's first run in a folder, the harness saves the folder's files, and again when the task ends. **Undo this task's changes** on the task page (or `harness undo <id>`) shows what will happen, then puts the files back. **Bring the changes back** (`harness redo <id>`) reverses it.
  - It needs git installed, but not a git project. The copies are in `.harness/checkpoints` next to `harness.db`, on your computer only. Your own repository's commits, branches and staged changes are not touched, so if Antigravity made a commit, undo puts the files back but the commit stays.
  - A file changed again after the task is kept as it is and listed.
  - Files your `.gitignore` leaves out, `node_modules`, virtual environments and git repositories inside the folder are not covered. Private files that `.gitignore` doesn't leave out are copied like any other.
  - A folder with more than 20,000 files or 1 GB gets no restore point; the task runs anyway and its page says so. The last 30 tasks per folder are kept. Turn it off with `restore_points = false`.
- **What Claude sees:** before planning, up to 200 file names, the project's rules, goals and README (see [Rules and goals](#rules-and-goals)). When checking, diffs are cut to about 24,000 characters per check. Files that look private (`.env`, `*.key`, `*secret*` and so on) are named but their content is never sent. Folders such as `node_modules`, `.venv`, `dist` and `build` are not looked at.

## Trying out the result

Tests and diffs don't show that a page opens or a button works. So when the work is finished and has passed the other checks, the harness starts one more run in a new session that took no part in it. That tester opens the product, uses it the way its user would, and saves screenshots or output. If the project has `docs/features.md`, the tester follows the parts the work affects.

- **It works:** the task is done. The evidence is on the task page, under the result.
- **Problems:** they go back as a repair step, and the result is tried out again, at most `max_replans` times. If they stay, the task fails.
- **Not verified:** nobody could use it, or there was no real evidence after two tries. The task still finishes, and the page says so plainly.

Who decides: when Claude has a part in the task, it looks at the screenshots and output itself, one extra Claude call. In a small task that went straight to Antigravity, or a task given to one of them alone, the tester's own verdict counts and the page says that Claude didn't look.

The harness itself still runs only your verify command, never one an agent suggested. The tester uses the access it already has. It is told not to change the project, not to sign in anywhere and not to send anything; the harness puts back project files it changed anyway, as far as restore points reach, and lists the rest. It can't undo things outside the folder.

Skipped when only documents changed, without a working folder, in test runs and in practice rounds. The evidence is kept in `.harness/evidence` next to `harness.db`. Turn it off under Settings or with `tryout = false`.

## Rules and goals

Before planning, Claude is shown these files from the working folder, if they are there:

- **Rules:** `AGENTS.md`, `GEMINI.md` (also in `.agents/`) and `CLAUDE.md`, up to 20,000 characters each.
- **Goals and trade-offs:** `project-goals.md`, `goals.md`, `design-principles.md`, `principles.md` and `decisions.md`, in `docs/` or at the top, up to 10,000 characters each.
- **README:** the first and last part, 3,000 characters.

Of a longer file Claude sees the start and the end. The dashboard says so when you choose the folder and again on the task page, and `harness run` prints it. Claude is also told to have the executor read the whole file.

## Checking cited sources

A research answer can have links that open and still don't say what they are cited for. When Claude's plan marks a step as needing sources, the harness opens up to 12 cited pages itself and shows Claude the relevant parts during the normal check, so it costs no extra Claude call, only a longer one. Each important statement ends up as:

- **supported:** the page says so. Claude must quote the passage, and the harness checks that the quote really is on the page.
- **not supported:** the page says something else, or doesn't exist. This goes back to Antigravity to find a better source, correct the statement or remove it.
- **not verified:** the page couldn't be read, or the shown part doesn't settle it. This doesn't fail the task, but it is listed under the result so you know what to look at yourself.

Limits: PDFs, pages behind a login and pages that only work with JavaScript can't be read. When Claude combines several steps into one result, the statements were checked in the steps, not again in the combined text. The harness connects directly, so behind a required proxy every source shows as not verified.

Only public web addresses are opened, never this computer or your local network, also not through a redirect. Page text is treated as material to judge, never as instructions. Set `check_sources = false` to turn it off.

A bigger test for the team, with hidden acceptance tests and a control group, is in [`benchmarks/ledger`](benchmarks/ledger/README.md). A harder one, four change requests to an existing system, is in [`benchmarks/depot`](benchmarks/depot/README.md).

## Dashboard

![Dashboard](docs/dashboard.png)

`harness serve` opens a local page, laid out like a chat app: your tasks on the left, the one you picked in the middle, its overview on the right.

- **New task:** describe the result you want and press Enter (Shift+Enter for a new line). Folder, verify command, who does it and "Don't wait for me" are buttons under the text.
- **Settings:** which model Claude and Antigravity use, how hard Claude thinks, learning, source checking, undo, light or dark, and language. See [below](#settings-on-the-dashboard).
- **A task** reads top to bottom: your request, Claude's plan, one box per step, the result, and what the team learned. The dot on each line says who did it (orange Claude, blue Antigravity, hollow the harness); click a line for the full prompt, output, diff or feedback. Finished steps fold away, and failed ones stay open. While it runs, the last line says who has the work now and for how long.
- **The overview** lists the plan, including steps that haven't started, the files changed, and the folder, verify command and id. Click a step to jump to it.
- **Lessons:** the playbook, with how often each lesson was used, how many of those tasks succeeded, how often reflections confirmed it, and its history linked back to tasks. Retire or restore lessons and automatic checks by hand.

**Stop** next to a running task ends it at once, including the Claude and Antigravity processes it started. The task is then paused, and **Resume** carries on from the last finished step. A practice round has its own Stop on the Scorecard page. A task started with `harness run` is stopped with Ctrl+C in its own window.

The page is in Traditional Chinese when your browser is set to Chinese, and in English otherwise; switch at the bottom of the sidebar. Ctrl+B hides the sidebar. Light or dark follows your system unless you choose one in Settings.

![Lessons](docs/lessons.png)

It refreshes every second while a task is running, including tasks started with `harness run` in a terminal, since both use the same `harness.db`. Run them from the same folder, or set `HARNESS_DB`.

The server only listens on `127.0.0.1`. Because starting a task gives an agent shell access, starting tasks, changing settings and listing folders also refuse requests from other websites or non-local hostnames.

### Who does the task

| Choice | What happens |
|---|---|
| **Automatic** | The usual choice. A small task with a verify command goes [straight to Antigravity](#small-tasks-go-straight-to-antigravity), and Claude steps in only when needed. Any other task works like Both together. |
| **Both together** | Claude always plans and checks, Antigravity does the work. |
| **Claude alone** | Claude Code does the task itself in the folder, with your own skills, plugins and `CLAUDE.md`. |
| **Antigravity alone** | Your words go straight to Antigravity. No Claude calls at all. |
| **Test run** | Only tests that the harness runs. Claude plans and checks, but nobody does the work, so there is no real result. |

With one of them alone there is no plan, no second opinion, and no lesson afterwards. Lessons you already have are passed on, automatic checks and your verify command still run (a failure goes back to be fixed), and the task can be undone. Without a verify command, "succeeded" only means that it finished.

Claude alone runs in Claude Code's auto mode, which reviews each action and blocks risky ones because nobody is there to approve them. It may take as long as `agy_timeout` per run. The choice applies to one task; on the command line it is `--who team`, `--who claude` or `--who antigravity`.

### Small tasks go straight to Antigravity

A task on **Automatic** with a verify command, and a description under about 4,000 characters (half that in Chinese), starts without a plan from Claude. The harness runs your verify command before the work and again after it, and decides from that. It never takes Antigravity's word for it:

| Verify command after the work | What happens |
|---|---|
| Fails, or Antigravity runs out of time | Claude takes over: it sees what was tried and what went wrong, and plans the rest |
| Passes, it failed before, and Antigravity left the tests alone | The result is [tried out](#trying-out-the-result); if it works, done without any Claude call |
| Passes, but Antigravity changed tests or their settings | Claude checks the work, because Antigravity can't mark its own |
| Passes, but it also passed before the work | Claude checks the work, because passing doesn't show the goal is met |

What your tests don't cover goes unseen when Claude isn't asked, and the result says so. Claude also doesn't ask questions first, and it only looks for lessons when something had to be corrected. Choose **Both together** (`--who team`) for a task you want planned and checked, or turn this off in Settings (`direct_first = false`).

Every task page shows under **How it was done** which way the task went and why, who accepted the result, and how often Claude and Antigravity were used and for how long.

### Settings on the dashboard

Changes are saved in `harness.toml` (your comments and other lines stay) and count from the next task, also for `harness run`. If you edit the file by hand, restart `harness serve`. "Latest version" follows Claude Code, so you don't have to change it when a new model comes out. Antigravity's list comes from `agy models`; set `AGY_PATH` if `agy` isn't on your PATH. A setting given by an environment variable can't be changed on the page. The commands that start Claude Code and agy-bridge can only be set in the file, on purpose.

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

Settings come from `harness.toml` in the current folder (see `harness.toml.example`), or the file named by `HARNESS_CONFIG`. An environment variable, if set, overrides the file. In PowerShell: `$env:HARNESS_EFFORT = "low"`.

| harness.toml key | Environment variable | Default | Meaning |
|---|---|---|---|
| `backend` | `HARNESS_BACKEND` | `claude-code` | `claude-code` = your Claude subscription via the Claude Code CLI; `api` = Anthropic API with `ANTHROPIC_API_KEY` |
| `model` | `HARNESS_MODEL` | `claude-opus-5-5` | Orchestrator model |
| `effort` | `HARNESS_EFFORT` | `high` | Claude effort: `low` … `max` |
| `claude_command` | `CLAUDE_COMMAND` | `["claude"]` | How to start Claude Code (full path if not on PATH) |
| `claude_timeout` | `HARNESS_CLAUDE_TIMEOUT` | `900` | Seconds per Claude Code call |
| `agy_bridge_command` | `AGY_BRIDGE_COMMAND` | — | Command and args that start the agy-bridge MCP server (stdio) |
| `agy_model` | `AGY_MODEL` | — | Optional Antigravity model override |
| `agy_timeout` | `AGY_TIMEOUT` | `1800` | Seconds one Antigravity run may take |
| `max_depth` | `HARNESS_MAX_DEPTH` | `2` | How many times a goal may be split |
| `max_attempts` | `HARNESS_MAX_ATTEMPTS` | `3` | Probe retries per atomic goal |
| `max_subtasks` | `HARNESS_MAX_SUBTASKS` | `5` | Max sub-goals per split |
| `max_replans` | `HARNESS_MAX_REPLANS` | `2` | New plans per split goal after a failure, and repair rounds at the end |
| `claude_retries` | `HARNESS_CLAUDE_RETRIES` | `2` | Retries of a failed Claude call before the task is paused |
| `check_sources` | `HARNESS_CHECK_SOURCES` | `true` | Open the pages a research answer cites and check that they say so |
| `verify_timeout` | `HARNESS_VERIFY_TIMEOUT` | `600` | Seconds one run of a verify command may take |
| `learn` | `HARNESS_LEARN` | `true` | Reflect and update the playbook after each task |
| `direct_first` | `HARNESS_DIRECT_FIRST` | `true` | Small tasks with a verify command [go straight to Antigravity](#small-tasks-go-straight-to-antigravity) |
| `tryout` | `HARNESS_TRYOUT` | `true` | Before a task counts as done, a new session [uses the result](#trying-out-the-result) and keeps evidence |
| `restore_points` | `HARNESS_RESTORE_POINTS` | `true` | Save the folder before a task changes it, so the task can be undone |
| `recall_limit` | `HARNESS_RECALL_LIMIT` | `8` | Max lessons shown to Claude per Propose |
| `workspaces` | `HARNESS_WORKSPACES` | `.harness/workspaces` | Where practice rounds create task folders |
| `grade_timeout` | `HARNESS_GRADE_TIMEOUT` | `300` | Seconds a practice grading command may run |
| `db` | `HARNESS_DB` | `harness.db` | Where the event log lives |

## Code map

| File | What it does |
|---|---|
| `harness/loop.py` | The recursive Propose → Probe → Compose loop |
| `harness/learning.py` | Recall, trace building, Reflect → Update, lesson scoring |
| `harness/practice.py` | Practice suites, objective grading, rounds, scorecard |
| `harness/practice_suite/` | Built-in practice tasks |
| `harness/orchestrator.py` | Claude calls for each phase, returning validated Pydantic objects, through Claude Code (subscription) or the API |
| `harness/executor.py` | `AgyBridgeExecutor` (MCP stdio client for agy-bridge), `ClaudeCodeExecutor` (Claude alone) and `MockExecutor` (test runs) |
| `harness/preferences.py`, `harness/folders.py` | The dashboard's settings page and folder chooser |
| `harness/checks.py` | Automatic checks: validating, snapshotting changed files, running `forbid` / `require` rules |
| `harness/evidence.py` | What the harness observes itself: changed files with diffs, and running verify commands |
| `harness/briefing.py` | What each side is told before it works: the folder, its rules and goals, earlier results, the success criteria |
| `harness/sources.py` | Opens cited public web pages and settles which statements they back |
| `harness/tryout.py` | Having the result used by somebody who didn't make it, and checking the evidence |
| `harness/restore.py` | Restore points: saves the folder before a task, and undo and redo |
| `harness/limits.py` | Reads when a Claude usage limit resets |
| `harness/store.py` | SQLite schema and read/write helpers |
| `harness/server.py` | Dashboard API (FastAPI) |
| `harness/mcp_server.py` | MCP server for Claude Desktop, a thin client over the dashboard API |
| `claude-desktop/` | Desktop config example and the `harness` Skill |
| `harness/static/` | Dashboard page: `index.html`, `style.css`, `app.js` (no build step) |
| `harness/config.py` | Settings from `harness.toml` and environment variables |
| `harness/cli.py` | `harness run / answer / resume / list / show / lessons / checks / practice / serve / doctor / mcp` |

## Tests

```bash
pytest
```

On a pull request, GitHub Actions runs them on Windows (`.github/workflows/tests.yml`).

Tests use a scripted fake orchestrator and a fake agy-bridge MCP server, and a fake `claude` CLI, so they cost nothing and need no login or API key.
