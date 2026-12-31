"""Local dashboard: a small FastAPI app over the SQLite event log.

    harness serve            # then open http://127.0.0.1:8765

The page polls the API about once a second, so it shows tasks started from the
page *and* tasks started with `harness run` in a terminal (both write to the
same harness.db).

Safety: the server only listens on localhost, and because a task gives an agent
shell access, the "start a task" endpoint refuses requests from other websites
(Origin check), from non-local hostnames (DNS-rebinding guard), and anything
that isn't JSON (which forces a browser CORS preflight we never approve).
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import checks as checklib
from . import briefing, folders, learning, practice, preferences, restore, tryout
from .config import Settings, clean_path
from .executor import alone, cannot_run, executor_for
from .loop import CannotResume, Harness, claim, pause, pause_orphans, submit_answers
from .orchestrator import Orchestrator, make_orchestrator
from .store import FolderBusy, Store

STATIC = Path(__file__).with_name("static")
# Types are spelled out because on Windows Python takes them from the registry, which can say
# text/plain for these, and browsers refuse a stylesheet served as that.
ASSETS = {"style.css": "text/css", "app.js": "text/javascript", "zh.js": "text/javascript"}
NO_CACHE = {"Cache-Control": "no-cache"}  # revalidate, so an updated harness never shows an old page
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]", "testserver"}


class NewRound(BaseModel):
    mock: bool = False
    only: list[str] | None = None
    label: str = ""


class NewLesson(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    applies_when: str = Field(min_length=1, max_length=500)
    reason: str = ""


class NewCheck(BaseModel):
    kind: str = Field(description="forbid | require")
    message: str = Field(min_length=1, max_length=500)
    pattern: str = ""
    glob: list[str] = []
    path: str = ""
    contains: list[str] = []
    scope: str = "global"
    applies_when: str = ""
    stage: str = ""
    lesson_id: str | None = None
    bad_examples: list[str] = []
    good_examples: list[str] = []
    reason: str = ""


class NewTask(BaseModel):
    goal: str = Field(min_length=1)
    cwd: str | None = None
    mock: bool = False
    who: Literal["auto", "team", "claude", "antigravity"] = Field(
        "auto", description="auto: like team, but a small task with a verify command goes to Antigravity first and Claude "
        "steps in when needed. team: Claude plans and checks, Antigravity does the work. Or one of them alone")
    verify: str = Field("", description="Command run in cwd to check the work; must exit 0")
    questions: Literal["ask", "assume", "off"] = Field(
        "off", description="If the goal is unclear: ask the user first, go with Claude's suggestions, or don't look")

    auto_resume: bool = Field(False, description="Carry on by itself when a Claude usage limit is over")


class Preferences(BaseModel):
    """Only the settings to change."""
    model_config = {"extra": "forbid"}
    model: str | None = None
    effort: str | None = None
    agy_model: str | None = None
    learn: bool | None = None
    check_sources: bool | None = None
    restore_points: bool | None = None
    direct_first: bool | None = None
    tryout: bool | None = None


class NewFolder(BaseModel):
    parent: str = Field(min_length=1)
    name: str


class AutoResume(BaseModel):
    on: bool


class Answers(BaseModel):
    answers: list[str] | None = Field(None, description="One per question, in order. Blank or missing: the suggested answer")


class Undo(BaseModel):
    redo: bool = Field(False, description="Bring undone changes back")
    preview: bool = Field(False, description="Only say what would happen")


RESUME_POLL = 20  # seconds between looks for tasks whose usage limit is over


def create_app(
    settings: Settings | None = None,
    store: Store | None = None,
    orchestrator_factory=None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    store = store or Store(settings.db_path)

    def make_orch(s: Settings) -> Orchestrator:
        return orchestrator_factory() if orchestrator_factory else make_orchestrator(s)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        clock = asyncio.create_task(resume_when_due())
        yield
        clock.cancel()

    app = FastAPI(title="Harness dashboard", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.store = store
    app.state.running: dict[str, asyncio.Task] = {}  # tasks started from this dashboard, by task id
    app.state.round_task = None
    app.state.agy_models = []

    # All endpoints are async so every DB call runs on the event loop thread
    # (the Store shares one sqlite connection).

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html", headers=NO_CACHE)

    @app.get("/static/{name}")
    async def asset(name: str):
        if name not in ASSETS:
            raise HTTPException(404, "No such file")
        return FileResponse(STATIC / name, media_type=ASSETS[name], headers=NO_CACHE)

    @app.get("/api/config")
    async def config():
        return {
            "model": settings.model,
            "effort": settings.effort,
            "max_depth": settings.max_depth,
            "max_attempts": settings.max_attempts,
            "agy_configured": bool(settings.agy_command),
            "learn": settings.learn,
            "direct_first": settings.direct_first,
            "backend": settings.backend,
            "db_path": str(settings.db_path),
        }

    @app.get("/api/settings")
    async def get_settings():
        return preferences.current(settings)

    @app.post("/api/settings")
    async def save_settings(body: Preferences, request: Request):
        """Change settings for the tasks started from now on, and remember them in harness.toml."""
        _guard_local(request)
        try:
            preferences.save(settings, body.model_dump(exclude_unset=True))
        except preferences.PreferenceError as e:
            raise HTTPException(400, str(e))
        return preferences.current(settings)

    @app.get("/api/agy-models")
    async def agy_models(request: Request):
        """The Antigravity models to choose from. Empty if Antigravity can't say."""
        _guard_host(request)
        if not app.state.agy_models:  # takes a few seconds, so ask once
            app.state.agy_models = await asyncio.to_thread(preferences.agy_models)
        return app.state.agy_models

    @app.get("/api/folders")
    async def list_folders(request: Request, path: str = ""):
        _guard_host(request)
        try:
            return await asyncio.to_thread(folders.listing, path)
        except folders.FolderError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/rules")
    async def rules(request: Request, path: str):
        """Which of a folder's rules and goals are too long for Claude to see in full."""
        _guard_host(request)
        cwd = clean_path(path)
        if not os.path.isdir(cwd):
            raise HTTPException(400, f"Working directory does not exist: {cwd}")
        docs = await asyncio.to_thread(briefing.documents, cwd)
        return {"cut": [f for f in briefing.reading(docs) if f["cut"]]}

    @app.post("/api/folders", status_code=201)
    async def new_folder(body: NewFolder, request: Request):
        _guard_local(request)
        try:
            return {"path": folders.create(body.parent, body.name)}
        except folders.FolderError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/tasks")
    async def list_tasks(limit: int = 50):
        pause_orphans(store)
        return store.tasks(limit)

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: str, after: int = 0):
        task = store.task(task_id)
        if not task:
            raise HTTPException(404, "No such task")
        return {"task": task, "nodes": store.nodes(task_id), "events": store.events(task_id, after), "usage": store.usage(task_id)}

    @app.get("/api/tasks/{task_id}/evidence/{attempt}/{name}")
    async def get_evidence(task_id: str, attempt: str, name: str, request: Request):
        """A screenshot or output from trying out the result."""
        _guard_host(request)
        if not (store.path and store.task(task_id) and tryout.TRY_NAME.fullmatch(attempt) and tryout.EVIDENCE_NAME.fullmatch(name)):
            raise HTTPException(404, "No such file")
        path = tryout.place(store, task_id) / attempt / name
        if not path.is_file():
            raise HTTPException(404, "No such file")
        return FileResponse(path, media_type=tryout.MEDIA[path.suffix[1:]], headers={"X-Content-Type-Options": "nosniff"})

    @app.get("/api/lessons")
    async def list_lessons(q: str = "", limit: int = 0, status: str = ""):
        """All lessons; with `q`, only those relevant to it, most relevant first."""
        out = []
        all_checks = store.checks()
        for les in store.lessons(status or None):
            les["win_rate"] = learning.win_rate(les)
            les["history"] = store.lesson_history(les["id"])
            les["checks"] = [{"id": c["id"], "kind": c["kind"], "status": c["status"], "runs": c["runs"],
                              "catches": c["catches"]} for c in all_checks if c["lesson_id"] == les["id"]]
            out.append(les)
        if q.strip():
            g = learning.tokens(q)
            scored = [(len(g & learning.tokens(x["text"] + " " + x["applies_when"])), x) for x in out]
            out = [x for n, x in sorted(scored, key=lambda p: (-(p[0] + p[1]["win_rate"]))) if n]
            # active ones first, relevance order kept within each group
            out.sort(key=lambda x: x["status"] != "active")
        else:
            # active first, then by how proven they are
            out.sort(key=lambda x: (x["status"] != "active", -x["uses"], -x["win_rate"]))
        return out[:limit] if limit > 0 else out

    @app.post("/api/lessons", status_code=201)
    async def add_lesson(body: NewLesson, request: Request):
        """Let a person (or Claude Desktop, on their behalf) teach the team a lesson."""
        _guard_local(request)
        lid = store.add_lesson(body.text.strip(), body.applies_when.strip(), None,
                               body.reason.strip() or "added by hand")
        les = store.lesson(lid)
        les["win_rate"] = learning.win_rate(les)
        return les

    @app.post("/api/lessons/{lesson_id}/{action}")
    async def curate_lesson(lesson_id: str, action: str, request: Request):
        """Let a person retire or restore a lesson by hand."""
        _guard_local(request)
        if action not in ("retire", "restore"):
            raise HTTPException(404, "Unknown action")
        if not store.lesson(lesson_id):
            raise HTTPException(404, "No such lesson")
        store.update_lesson(lesson_id, None, action, "by hand on the dashboard",
                            status="retired" if action == "retire" else "active")
        if action == "retire":
            store.retire_checks_for_lesson(lesson_id, None, "its lesson was retired by hand")
        return store.lesson(lesson_id)

    @app.get("/api/checks")
    async def list_checks(status: str = ""):
        out = store.checks(status or None)
        for c in out:
            c["history"] = store.check_history(c["id"])
        out.sort(key=lambda c: c["status"] != "active")
        return out

    @app.post("/api/checks", status_code=201)
    async def add_check(body: NewCheck, request: Request):
        """Turn a rule into an automatic check. Rejected (400) if the spec or its self-test fails."""
        _guard_local(request)
        spec = {"pattern": body.pattern, "glob": body.glob, "path": body.path, "contains": body.contains,
                "examples": {"bad": body.bad_examples, "good": body.good_examples}}
        try:
            cid = checklib.create(store, body.kind, spec, body.message, body.scope, body.applies_when, body.stage,
                                  body.lesson_id, None, body.reason.strip() or "added by hand")
        except checklib.CheckError as e:
            raise HTTPException(400, str(e))
        return store.check(cid)

    @app.post("/api/checks/{check_id}/{action}")
    async def curate_check(check_id: str, action: str, request: Request):
        _guard_local(request)
        if action not in ("retire", "restore"):
            raise HTTPException(404, "Unknown action")
        if not store.check(check_id):
            raise HTTPException(404, "No such check")
        store.set_check_status(check_id, "retired" if action == "retire" else "active", None, "by hand")
        return store.check(check_id)

    @app.get("/api/scorecard")
    async def get_scorecard():
        card = practice.scorecard(store)
        card["suite"] = [{"id": t.id, "title": t.title, "category": t.category} for t in practice.load_suite()]
        card["running"] = any(r["status"] == "running" for r in card["rounds"]) and app.state.round_task is not None \
            and not app.state.round_task.done()
        return card

    @app.post("/api/practice", status_code=202)
    async def start_round(body: NewRound, request: Request):
        _guard_local(request)
        if app.state.round_task is not None and not app.state.round_task.done():
            raise HTTPException(409, "A practice round is already running")
        _guard_runnable({"mock": body.mock})
        try:
            tasks = practice.load_suite(None, body.only or None)
        except ValueError as e:
            raise HTTPException(400, str(e))
        round_id = store.create_round(body.label)
        s = replace(settings)  # settings changed on the page meanwhile count from the next round
        executor = executor_for(s, {"mock": body.mock})

        async def run():
            async with executor:
                await practice.run_round(s, store, lambda: make_orch(s), executor, tasks, round_id=round_id)

        # On the task itself, not inside run(): a round stopped before it began never enters run().
        t = asyncio.create_task(run())
        t.add_done_callback(lambda t: (t.cancelled() or t.exception()) and store.finish_round(round_id, "stopped"))
        app.state.round_task = t
        return {"round_id": round_id}

    @app.post("/api/tasks", status_code=202)
    async def start_task(body: NewTask, request: Request):
        _guard_local(request)
        _guard_runnable({"mock": body.mock, "who": body.who})
        goal = body.goal.strip()
        if not goal:
            raise HTTPException(400, "The task is empty")
        cwd = clean_path(body.cwd) if body.cwd and body.cwd.strip() else None
        if cwd and not os.path.isdir(cwd):
            raise HTTPException(400, f"Working directory does not exist: {cwd}")

        verify = body.verify.strip()
        if verify and not cwd:
            raise HTTPException(400, "A verify command needs a working folder to run in")

        try:
            task_id = store.create_task(goal, cwd, {k: v for k, v in (
                ("verify", verify), ("mock", body.mock), ("who", body.who if body.who != "team" else ""), ("questions", body.questions if body.questions != "off" else ""),
                ("auto_resume", body.auto_resume)) if v})
        except FolderBusy as e:
            raise HTTPException(409, str(e))
        launch(task_id, lambda h: h.run_task(goal, cwd, task_id=task_id))
        return {"task_id": task_id}

    @app.post("/api/tasks/{task_id}/resume", status_code=202)
    async def resume_task(task_id: str, request: Request):
        """Carry on with a paused task."""
        _guard_local(request)
        if not store.task(task_id):
            raise HTTPException(404, "No such task")
        carry_on(task_id)
        return {"task_id": task_id}

    def carry_on(task_id: str) -> None:
        _guard_runnable(store.task(task_id)["options"])
        try:
            claim(store, task_id)
        except CannotResume as e:
            raise HTTPException(409, str(e))
        launch(task_id, lambda h: h.resume_task(task_id, claimed=True))

    @app.post("/api/tasks/{task_id}/auto-resume")
    async def auto_resume(task_id: str, body: AutoResume, request: Request):
        """Choose whether a task carries on by itself when a Claude usage limit is over."""
        _guard_local(request)
        task = store.task(task_id)
        if not task:
            raise HTTPException(404, "No such task")
        if task["status"] != "paused":
            raise HTTPException(409, "This task is not paused")
        paused = next((e["payload"] for e in reversed(store.events(task_id)) if e["phase"] == "paused"), {})
        store.set_option(task_id, "auto_resume", body.on)
        store.set_resume_at(task_id, paused.get("limit_over_at") if body.on else None)
        return {"task_id": task_id, "resume_at": store.task(task_id)["resume_at"]}

    async def resume_when_due():
        while True:
            try:
                for tid in store.due(time.time()):
                    if store.folder_user(store.task(tid)["cwd"], tid):
                        continue  # another task is in its folder: look again later
                    try:
                        carry_on(tid)
                    except HTTPException:  # its folder is gone, say: the person has to look at it
                        store.set_resume_at(tid, None)
            except Exception as e:  # a database that is busy for a moment must not end this for the night
                print(f"Could not look for tasks to resume, trying again: {type(e).__name__}: {e}", file=sys.stderr)
            await asyncio.sleep(RESUME_POLL)

    @app.post("/api/tasks/{task_id}/answer", status_code=202)
    async def answer_task(task_id: str, body: Answers, request: Request):
        """Answer Claude's questions about a waiting task, and start the work."""
        _guard_local(request)
        task = store.task(task_id)
        if not task:
            raise HTTPException(404, "No such task")
        _guard_runnable(task["options"])
        try:
            submit_answers(store, task_id, body.answers)
        except CannotResume as e:
            raise HTTPException(409, str(e))
        launch(task_id, lambda h: h.resume_task(task_id, claimed=True))
        return {"task_id": task_id}

    @app.post("/api/tasks/{task_id}/stop")
    async def stop_task(task_id: str, request: Request):
        """Stop a running task now. It ends up paused, so it can be resumed."""
        _guard_local(request)
        task = store.task(task_id)
        if not task:
            raise HTTPException(404, "No such task")
        if task["status"] != "running":  # includes a finished task Claude is still learning from
            raise HTTPException(409, "This task is not running")
        t = app.state.running.get(task_id)
        if t is None:
            if app.state.round_task is not None and not app.state.round_task.done() and task["goal"].startswith("[practice: "):
                raise HTTPException(409, "This task belongs to a practice round. Stop the round on the Scorecard page.")
            raise HTTPException(409, "This task runs in another window. Press Ctrl+C there to stop it.")
        await _cancel(t)
        return {"task_id": task_id, "status": store.task(task_id)["status"]}

    @app.post("/api/tasks/{task_id}/undo")
    async def undo_task(task_id: str, body: Undo, request: Request):
        """Put the task's folder back to how it was before, or bring its changes back."""
        _guard_local(request)
        if store.path is None:
            raise HTTPException(409, "This task has no restore point.")

        def work():  # may take seconds in a big folder, so off this thread and with its own connection
            own = Store(store.path)
            try:
                return restore.undo(own, task_id, body.redo, body.preview)
            finally:
                own.close()

        try:
            return await asyncio.to_thread(work)
        except restore.RestoreError as e:
            raise HTTPException(409, str(e))

    @app.post("/api/practice/stop")
    async def stop_round(request: Request):
        _guard_local(request)
        t = app.state.round_task
        if t is None or t.done():
            raise HTTPException(409, "No practice round is running")
        await _cancel(t)
        return {"stopped": True}

    def _guard_runnable(options: dict) -> None:
        if why := cannot_run(settings, options):
            raise HTTPException(400, why)

    def launch(task_id: str, go) -> None:
        """Run a task in the background, with its own executor and with the settings as they are now."""
        s, options = replace(settings), store.task(task_id)["options"]

        async def run():
            try:
                async with executor_for(s, options) as executor:
                    await go(Harness(s, store, None if alone(options) else make_orch(s), executor))
            except BaseException as e:  # the harness already paused it; this catches executor startup errors
                if store.task(task_id)["status"] == "running":
                    pause(store, task_id, e)
                if not isinstance(e, Exception):
                    raise

        def ended(t: asyncio.Task) -> None:
            app.state.running.pop(task_id, None)
            if t.cancelled() and store.task(task_id)["status"] == "running":  # stopped before run() began
                pause(store, task_id, asyncio.CancelledError())

        t = asyncio.create_task(run())
        app.state.running[task_id] = t
        t.add_done_callback(ended)

    return app


async def _cancel(t: asyncio.Task, wait: float = 15) -> None:
    """Cancel and wait until it has let go of its subprocesses (or `wait` seconds have passed)."""
    t.cancel()
    await asyncio.wait({t}, timeout=wait)


def _guard_host(request: Request) -> None:
    host = (request.headers.get("host") or "").rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:
        raise HTTPException(403, "Dashboard only accepts requests addressed to localhost")


def _guard_local(request: Request) -> None:
    _guard_host(request)
    origin = request.headers.get("origin")
    if origin and (urlparse(origin).hostname or "") not in LOCAL_HOSTS:
        raise HTTPException(403, "Cross-site request refused")
    if not (request.headers.get("content-type") or "").startswith("application/json"):
        raise HTTPException(415, "JSON required")


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn

    # Look before starting: uvicorn would only print a raw socket error.
    with socket.socket() as s:
        s.settimeout(1)
        if s.connect_ex((host, port)) == 0:
            raise SystemExit(f"Something is already running on http://{host}:{port}, probably another harness dashboard. "
                             f"Open that address, or choose another port: harness serve --port {port + 1}")
    print(f"Harness dashboard on http://{host}:{port}  (Ctrl+C to stop)")
    server = uvicorn.Server(uvicorn.Config(create_app(), host=host, port=port, log_level="warning"))
    # Run on asyncio's default loop. On Windows that is the Proactor loop, which can start
    # subprocesses (Claude Code, agy-bridge); uvicorn.run() may switch to one that can't.
    try:
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        pass
