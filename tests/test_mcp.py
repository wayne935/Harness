"""The Claude Desktop MCP server, end to end against a real dashboard on a free port."""

import asyncio
import json
import socket
import threading
import time

import pytest
import uvicorn

from mcp import Client

from harness.config import Settings
from mcp.server.mcpserver.exceptions import ToolError

from harness.mcp_server import HarnessAPI, build_server
from harness.orchestrator import Question
from harness.server import create_app
from harness.store import Store
from test_loop import ScriptedOrchestrator


class Asking(ScriptedOrchestrator):
    async def propose(self, goal, *a, **k):
        self.questions = [Question(question="Which one?", options=["A", "B"], suggested="A")] if "vague" in goal else []
        return await super().propose(goal, *a, **k)


@pytest.fixture
def dashboard(tmp_path):
    s = Settings(db_path=tmp_path / "h.db", workspace_root=tmp_path / "ws")
    app = create_app(s, Store(s.db_path), orchestrator_factory=lambda: Asking([False, True, True]))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(5)


def call(mcp, name, **args):
    """Call a tool the way Claude Desktop would: through a real MCP client session."""
    async def go():
        async with Client(mcp) as c:
            return await c.call_tool(name, args)

    r = asyncio.run(go())
    assert not r.is_error, r.content
    out = r.structured_content
    if out is None:  # plain dict results come back as JSON text
        texts = [c.text for c in r.content]
        return json.loads(texts[0]) if len(texts) == 1 else [json.loads(t) for t in texts]
    # list results are wrapped as {"result": [...]}
    return out["result"] if set(out) == {"result"} else out


def test_tools_are_listed(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))
    async def go():
        async with Client(mcp) as c:
            return (await c.list_tools()).tools

    names = {t.name for t in asyncio.run(go())}
    assert {"start_task", "task_status", "list_tasks", "find_lessons", "add_lesson", "retire_lesson",
            "start_practice_round", "scorecard", "harness_info", "list_checks", "add_check", "retire_check"} <= names


def test_start_task_returns_at_once_then_status_reports_progress(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))
    r = call(mcp, "start_task", goal="SPLIT build app", mock=True)
    assert r["task_id"] and r["dashboard"].endswith("#task=" + r["task_id"])
    deadline = time.time() + 10
    while time.time() < deadline:
        st = call(mcp, "task_status", task_id=r["task_id"])
        if st["status"] != "running" and st["learning"] not in (None, "pending"):
            break
        time.sleep(0.1)
    assert st["status"] in ("succeeded", "failed")
    assert st["steps"]["total"] >= 1 and st["recent_events"]
    assert any(t["task_id"] == r["task_id"] for t in call(mcp, "list_tasks"))


def test_lessons_add_find_retire(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))
    les = call(mcp, "add_lesson", text="Run pytest before reporting success", applies_when="python code changes")
    call(mcp, "add_lesson", text="Cite the official docs", applies_when="research questions")
    found = call(mcp, "find_lessons", query="fix a bug in python code")
    assert [x["id"] for x in found] == [les["id"]]
    assert call(mcp, "retire_lesson", lesson_id=les["id"])["status"] == "retired"
    assert call(mcp, "find_lessons", query="python code") == []
    assert call(mcp, "find_lessons", query="python code", include_retired=True)[0]["status"] == "retired"


def test_scorecard_and_info(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))
    assert call(mcp, "harness_info")["dashboard"] == dashboard
    card = call(mcp, "scorecard")
    assert card["rounds"] == [] and "fizzbuzz" in card["suite"]


def test_clear_error_when_dashboard_is_down():
    api = HarnessAPI("http://127.0.0.1:9", autostart=False, timeout=2)
    with pytest.raises(ToolError, match="harness serve"):
        api.call("GET", "/api/config")


def test_add_lesson_endpoint_guards_cross_site(tmp_path):
    from fastapi.testclient import TestClient

    s = Settings(db_path=tmp_path / "h.db")
    with TestClient(create_app(s, Store(s.db_path))) as c:
        r = c.post("/api/lessons", json={"text": "x", "applies_when": "y"}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert c.post("/api/lessons", json={"text": "x", "applies_when": "y"}).status_code == 201


def test_unknown_task_is_a_readable_tool_error(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))

    async def go():
        async with Client(mcp) as c:
            return await c.call_tool("task_status", {"task_id": "nope"})

    r = asyncio.run(go())
    assert r.is_error and "No such task" in r.content[0].text


def test_add_list_retire_check(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))
    c = call(mcp, "add_check", kind="forbid", message="No print debugging", pattern=r"^\s*print\(",
             glob=["*.py"], bad_examples=["print(x)"], good_examples=["log.info(x)"])
    assert c["stage"] == "probe"
    assert [x["id"] for x in call(mcp, "list_checks")] == [c["id"]]
    assert call(mcp, "retire_check", check_id=c["id"])["status"] == "retired"
    assert call(mcp, "list_checks") == []


def test_add_check_explains_a_rejected_rule(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))

    async def go():
        async with Client(mcp) as c:
            return await c.call_tool("add_check", {"kind": "forbid", "message": "m", "pattern": "foo",
                                                   "bad_examples": ["bar"]})

    r = asyncio.run(go())
    assert r.is_error and "self-test failed" in r.content[0].text


def wait_status(mcp, tid, *wanted):
    deadline = time.time() + 10
    while time.time() < deadline:
        st = call(mcp, "task_status", task_id=tid)
        if st["status"] in wanted:
            return st
        time.sleep(0.1)
    raise AssertionError(st)


def test_questions_are_answered_through_mcp(dashboard):
    mcp = build_server(HarnessAPI(dashboard, autostart=False))
    tid = call(mcp, "start_task", goal="something vague", mock=True)["task_id"]
    st = wait_status(mcp, tid, "waiting")
    assert st["questions"] == [{"question": "Which one?", "options": ["A", "B"], "suggested": "A"}]
    assert call(mcp, "answer_questions", task_id=tid, answers=["B"])["task_id"] == tid
    assert "questions" not in wait_status(mcp, tid, "succeeded", "failed")

    tid = call(mcp, "start_task", goal="something vague", mock=True, unattended=True)["task_id"]
    wait_status(mcp, tid, "succeeded", "failed")


def test_a_task_can_be_given_to_one_of_them(dashboard, monkeypatch):
    monkeypatch.setattr("harness.server.cannot_run", lambda settings, options: f"no {options['who']} here")
    mcp = build_server(HarnessAPI(dashboard, autostart=False))
    with pytest.raises(AssertionError, match="no antigravity here"):
        call(mcp, "start_task", goal="x", who="antigravity")
