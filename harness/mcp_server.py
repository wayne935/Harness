"""MCP server so Claude Desktop (or any MCP client) can drive the harness.

    harness mcp --home C:\\Users\\you\\Harness

Claude Desktop starts this over stdio (see README, "Use it from Claude Desktop").
It is a thin client over the dashboard's HTTP API (`harness serve`), so:

- tasks run inside the dashboard process and keep running if you close Desktop;
- everything shows up live on http://127.0.0.1:8765 as usual;
- there is one writer to harness.db.

If the dashboard isn't running, the first tool call starts it in the background
(turn that off with --no-autostart).

Claude Desktop gives up on a tool call after about 60 seconds, and tasks take
minutes, so nothing here waits for a task: `start_task` returns a task id at
once and `task_status` reports progress.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import tryout
from .briefing import cut_files
from .sources import tally

INSTRUCTIONS = """\
Tools for a local agent harness on this computer. Claude (via the user's Claude
Code subscription) orchestrates and Antigravity executes, using a
Propose -> Probe -> Compose loop, and the team learns lessons after every task.

- Hand real work (code changes, multi-step research) to start_task. It returns a
  task id immediately; the work takes minutes. Do not loop on task_status. Check
  it when the user asks, or once or twice with a pause, and share the dashboard
  link so the user can watch.
- Before planning something yourself, find_lessons shows what the team already
  learned about similar work.
- Only add_lesson when the user states a rule they want the team to follow.
- When a rule keeps being broken and can be checked mechanically (a pattern that
  must not appear in changed files, a file that must exist), add_check makes the
  harness enforce it after every executor run. Confirm the rule with the user first.
"""

DEFAULT_URL = "http://127.0.0.1:8765"
SHORT = 400  # characters of any one result/payload shown to Claude


class HarnessDown(ToolError):
    pass


# ToolError messages are shown to Claude as the tool's answer, so they say what to do.


class HarnessAPI:
    """A tiny JSON client for the dashboard API (stdlib only)."""

    def __init__(self, base_url: str = DEFAULT_URL, autostart: bool = True, timeout: float = 20):
        self.base_url = base_url.rstrip("/")
        self.autostart = autostart
        self.timeout = timeout
        self._started: subprocess.Popen | None = None
        # never through a proxy: the dashboard is on this computer, and a system proxy can't reach it
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    # --- transport ---------------------------------------------------------
    def _request(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v not in (None, "")})
        data = json.dumps(body).encode() if body is not None else None
        # The dashboard only accepts JSON writes addressed to localhost; urllib sends Host for us.
        req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with self._open(req, timeout=self.timeout) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read()).get("detail", "")
            except Exception:
                detail = ""
            raise ToolError(f"Harness answered {e.code}: {detail or e.reason}") from None
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            raise HarnessDown(str(getattr(e, "reason", e))) from None

    def call(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        try:
            return self._request(method, path, body, query)
        except HarnessDown:
            if not self.autostart:
                raise ToolError(
                    f"The harness dashboard isn't running at {self.base_url}. "
                    "Start it with `harness serve` in the Harness folder, then try again."
                ) from None
            self.start_dashboard()
            return self._request(method, path, body, query)

    def start_dashboard(self, wait: float = 15) -> None:
        """Start `harness serve` in the background, in the current folder (the harness home)."""
        if self._started is None or self._started.poll() is not None:
            port = urllib.parse.urlparse(self.base_url).port or 8765
            log_dir = Path(".harness")
            log_dir.mkdir(parents=True, exist_ok=True)
            log = open(log_dir / "serve.log", "ab")
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            else:
                kwargs["start_new_session"] = True
            # stdout must never be inherited: it is the MCP channel to Claude Desktop.
            self._started = subprocess.Popen(
                [sys.executable, "-m", "harness.cli", "serve", "--port", str(port)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **kwargs,
            )
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                self._request("GET", "/api/config")
                return
            except HarnessDown:
                time.sleep(0.3)
        raise ToolError(
            f"Started `harness serve` but it didn't answer at {self.base_url} within {wait:.0f}s. "
            "See .harness/serve.log in the Harness folder."
        )


# --- shaping results for Claude ------------------------------------------------
def _short(v, n: int = SHORT) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[: n - 1] + "…"


def _lesson(les: dict) -> dict:
    return {
        "id": les["id"], "text": les["text"], "applies_when": les["applies_when"], "status": les["status"],
        "uses": les["uses"], "success_rate": round(les.get("win_rate", 0.5) * 100),
    }


def _title(goal: str) -> str:
    """A step's short name: its \u3010title\u3011, or else its first line."""
    m = re.match(r"\s*\u3010([^\u3011]{1,80})\u3011", goal)
    return m[1] if m else _short(goal.strip().split("\n")[0], 80)


def _progress(nodes: list[dict], events: list[dict]) -> dict:
    """Progress over the plan's own steps, counting those not started yet. Parts of a step aren't counted."""
    root = next((n for n in nodes if n["parent_id"] is None), None)
    if root is None or root["kind"] != "split":
        tops, todo = [root] if root else [], 0
    else:
        tops = [n for n in nodes if n["parent_id"] == root["id"]]
        plan = next((e for e in reversed(events) if e["node_id"] == root["id"] and e["phase"] in ("propose", "replan")
                     and e["payload"]["subgoals"]), None)
        begun = sum(n["kind"] != "repair" and n["created_at"] >= plan["ts"] for n in tops) if plan else 0
        todo = max(0, len(plan["payload"]["subgoals"]) - begun) if plan and root["status"] == "running" else 0
    count = lambda status: sum(n["status"] == status for n in tops)  # noqa: E731
    now = next((n for n in reversed(nodes) if n["status"] == "running" and n is not root), None)
    return {"total": len(tops) + todo, "running": count("running"), "succeeded": count("succeeded"),
            "failed": count("failed"), "not_started": todo, **({"now": _title(now["goal"])} if now else {})}


def summarize_task(data: dict, url: str, recent: int = 8) -> dict:
    task, nodes, events = data["task"], data["nodes"], data["events"]
    elapsed = (task.get("finished_at") or time.time()) - task["created_at"]
    asked = next((e["payload"]["questions"] for e in reversed(events) if e["phase"] == "propose"), []) \
        if task["status"] == "waiting" else None
    learned = next((e["payload"] for e in reversed(events) if e["phase"] == "update"), None)
    return {
        "task_id": task["id"],
        "goal": _short(task["goal"], 600),
        "status": task["status"],
        **({"questions": asked, "next": "Ask the user these questions, then call answer_questions."} if asked else {}),
        "result": _short(task.get("result") or "", 1500) or None,
        **({"cited_sources": cited} if (cited := tally(events)) else {}),
        **({"route": r} if (r := (task.get("options") or {}).get("route")) else {}),
        **({"usage": u} if (u := data.get("usage")) else {}),
        **({"tried_out": {k: t[k] for k in ("outcome", "summary", "why", "not_tried") if t.get(k)}} if (t := tryout.last(events)) else {}),
        **({"claude_saw_only_part_of": [f["path"] for f in cut]} if (cut := cut_files(events)) else {}),
        "minutes": round(elapsed / 60, 1),
        "steps": _progress(nodes, events),
        "executor_runs": sum(e["phase"] == "probe_result" for e in events),
        "recent_events": [f"{e['actor']}/{e['phase']}: {_short(e['payload'], 200)}" for e in events[-recent:]],
        "learning": _short(learned, 600) if learned else ("pending" if task["status"] not in ("running", "paused", "waiting") else None),
        "dashboard": f"{url}/#task={task['id']}",
    }


def build_server(api: HarnessAPI) -> MCPServer:
    mcp = MCPServer("harness", instructions=INSTRUCTIONS)
    url = api.base_url

    @mcp.tool()
    def harness_info() -> dict:
        """Check the harness is up and show its settings and the dashboard link."""
        cfg = api.call("GET", "/api/config")
        return {"dashboard": url, **cfg}

    @mcp.tool()
    def start_task(goal: str, cwd: str | None = None, mock: bool = False, unattended: bool = False,
                   who: str = "auto") -> dict:
        """Start a task in the background and return its id right away.

        goal: what to achieve, with success criteria if you know them.
        cwd: folder on this computer the executor works in (absolute path). Omit for research-only tasks.
        mock: dry run: Claude plans and checks, but nobody does the work and no file changes.
        who: "auto" (the harness decides), "team" (Claude plans and checks, Antigravity does the work), or "claude" or "antigravity" to give the
            whole task to one of them, without a second opinion. Leave it at "auto" unless the user says otherwise.
        unattended: false: if the goal leaves something important open, the task waits with up to 3 questions; get
            them with task_status after about a minute. Set true only when the user said the task should run without
            them (overnight, say): the team goes with its own suggestions, and after a Claude usage limit it carries
            on by itself, which uses the fresh allowance.
        """
        r = api.call("POST", "/api/tasks", {"goal": goal, "cwd": cwd, "mock": mock, "who": who,
                                              "questions": "assume" if unattended else "ask",
                                              "auto_resume": unattended})
        return {
            "task_id": r["task_id"],
            "dashboard": f"{url}/#task={r['task_id']}",
            "note": "Running in the background; usually takes several minutes. Check with task_status.",
        }

    @mcp.tool()
    def task_status(task_id: str) -> dict:
        """Progress or result of a task: status, step counts, recent events, what the team learned."""
        return summarize_task(api.call("GET", f"/api/tasks/{urllib.parse.quote(task_id)}"), url)

    @mcp.tool()
    def answer_questions(task_id: str, answers: list[str] | None = None) -> dict:
        """Answer a waiting task's questions (see task_status) so the work starts.

        answers: the user's answers, one per question in order: an option or their own words. An empty string, or
        leaving out `answers`, takes the suggested answer. Ask the user; don't decide for them.
        """
        r = api.call("POST", f"/api/tasks/{urllib.parse.quote(task_id)}/answer", {"answers": answers})
        return {"task_id": r["task_id"], "dashboard": f"{url}/#task={r['task_id']}"}

    @mcp.tool()
    def resume_task(task_id: str) -> dict:
        """Carry on with a paused task (for example after a usage limit reset). Finished steps are kept."""
        r = api.call("POST", f"/api/tasks/{urllib.parse.quote(task_id)}/resume", {})
        return {"task_id": r["task_id"], "dashboard": f"{url}/#task={r['task_id']}"}

    @mcp.tool()
    def list_tasks(limit: int = 10) -> list[dict]:
        """Recent tasks, newest first."""
        return [
            {"task_id": t["id"], "goal": _short(t["goal"], 200), "status": t["status"],
             "steps": t["node_count"], "executor_runs": t["probe_count"],
             "started": time.strftime("%Y-%m-%d %H:%M", time.localtime(t["created_at"]))}
            for t in api.call("GET", "/api/tasks", query={"limit": max(1, min(limit, 50))})
        ]

    @mcp.tool()
    def find_lessons(query: str = "", limit: int = 8, include_retired: bool = False) -> list[dict]:
        """Lessons the team has learned. With a query, only the relevant ones, best first."""
        rows = api.call("GET", "/api/lessons",
                        query={"q": query, "limit": max(1, min(limit, 50)), "status": "" if include_retired else "active"})
        return [_lesson(x) for x in rows]

    @mcp.tool()
    def add_lesson(text: str, applies_when: str) -> dict:
        """Teach the team a rule the user asked for. It is recalled in future tasks and scored like any other.

        text: the actionable rule, e.g. "Run the tests before reporting success".
        applies_when: keywords or situations where it helps, e.g. "python code changes".
        """
        return _lesson(api.call("POST", "/api/lessons", {"text": text, "applies_when": applies_when,
                                                         "reason": "added from Claude Desktop"}))

    @mcp.tool()
    def retire_lesson(lesson_id: str, restore: bool = False) -> dict:
        """Retire a lesson that misleads the team (or restore a retired one)."""
        action = "restore" if restore else "retire"
        return _lesson(api.call("POST", f"/api/lessons/{urllib.parse.quote(lesson_id)}/{action}", {}))

    @mcp.tool()
    def list_checks(include_retired: bool = False) -> list[dict]:
        """Automatic checks the harness enforces after every executor run, with how often each caught a problem."""
        rows = api.call("GET", "/api/checks", query={"status": "" if include_retired else "active"})
        return [{"id": c["id"], "kind": c["kind"], "message": c["message"], "scope": c["scope"],
                 "applies_when": c["applies_when"], "stage": c["stage"], "status": c["status"],
                 "runs": c["runs"], "catches": c["catches"], "lesson_id": c["lesson_id"],
                 "spec": {k: v for k, v in c["spec"].items() if k != "examples"}} for c in rows]

    @mcp.tool()
    def add_check(kind: str, message: str, pattern: str = "", glob: list[str] | None = None, path: str = "",
                  contains: list[str] | None = None, scope: str = "global", applies_when: str = "",
                  lesson_id: str | None = None, bad_examples: list[str] | None = None,
                  good_examples: list[str] | None = None) -> dict:
        """Turn a rule into an automatic check that runs after every executor run (no shell commands).

        kind: "forbid" (pattern must not appear in files the executor changed) or
              "require" (file at `path` must exist, optionally mentioning `contains` / matching `pattern`).
        message: the rule in words; the executor sees it when the check fails.
        pattern: a Python regular expression. glob: file patterns for forbid, e.g. ["*.py"].
        scope: "global" or "project:<absolute folder>". applies_when: keywords the task goal must share (empty = always).
        lesson_id: the lesson this check enforces, if any.
        bad_examples / good_examples: snippets the check must flag / must allow; it is rejected if not.
        """
        body = {"kind": kind, "message": message, "pattern": pattern, "glob": glob or [], "path": path,
                "contains": contains or [], "scope": scope, "applies_when": applies_when, "lesson_id": lesson_id,
                "bad_examples": bad_examples or [], "good_examples": good_examples or [],
                "reason": "added from Claude Desktop"}
        c = api.call("POST", "/api/checks", body)
        return {"id": c["id"], "kind": c["kind"], "message": c["message"], "scope": c["scope"], "stage": c["stage"]}

    @mcp.tool()
    def retire_check(check_id: str, restore: bool = False) -> dict:
        """Stop enforcing a check (or restore a retired one)."""
        c = api.call("POST", f"/api/checks/{urllib.parse.quote(check_id)}/{'restore' if restore else 'retire'}", {})
        return {"id": c["id"], "status": c["status"], "message": c["message"]}

    @mcp.tool()
    def start_practice_round(only: list[str] | None = None, label: str = "", mock: bool = False) -> dict:
        """Start a graded practice round in the background (takes a while). See results with scorecard.

        only: practice task ids to run (default: the whole suite).
        label: a note for this round, e.g. "after prompt change".
        """
        r = api.call("POST", "/api/practice", {"only": only, "label": label, "mock": mock})
        return {"round_id": r["round_id"], "dashboard": f"{url}/#scorecard"}

    @mcp.tool()
    def scorecard() -> dict:
        """Practice results per round: pass rate, executor runs, overconfidence, playbook size."""
        card = api.call("GET", "/api/scorecard")
        rounds = [
            {"round_id": r["id"], "label": r.get("label") or "", "status": r["status"],
             "passed": f"{r['passed']}/{r['n']}", "avg_runs": r["avg_runs"] and round(r["avg_runs"], 1),
             "overconfident": r["overconfident"], "lessons_active": r["lessons_active"],
             "failed": [x["practice_id"] for x in r["results"] if not x["passed"]]}
            for r in card["rounds"]
        ]
        return {"running": card.get("running", False), "suite": [t["id"] for t in card["suite"]], "rounds": rounds}

    return mcp


def run(home: str | None, url: str, autostart: bool) -> None:
    if home:
        # Desktop starts us in some other folder; harness.toml, harness.db and the
        # dashboard all live in the harness home.
        os.chdir(os.path.expanduser(home))
    build_server(HarnessAPI(url, autostart=autostart)).run("stdio")
