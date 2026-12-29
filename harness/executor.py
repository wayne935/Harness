"""Executors: the "hands" of the team.

`AgyBridgeExecutor` talks to Antigravity through the agy-bridge MCP server
(launched as a local stdio subprocess). `MockExecutor` is a stand-in for tests
and for trying the harness without Antigravity installed.
"""

from __future__ import annotations

import json
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Protocol

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


@dataclass
class ExecResult:
    output: str
    session_id: str | None = None
    is_error: bool = False


class Executor(Protocol):
    async def run(self, prompt: str, cwd: str | None) -> ExecResult: ...
    async def follow_up(self, session_id: str, question: str, cwd: str | None) -> ExecResult: ...


# The last line agy-bridge adds: "[agy-bridge] model: X | session: <id> (use follow_up to continue)".
# Only that line counts: the text above it is Antigravity's own and may well talk about session ids.
_SESSION_RE = re.compile(r"^\[agy-bridge\].*\bsession: (\S+) \(use follow_up", re.MULTILINE)

BRIDGE_GRACE = 60  # seconds the bridge gets on top, so that it ends a slow run itself before we stop listening


def _parse_tool_result(result) -> ExecResult:
    """Turn an MCP CallToolResult into an ExecResult, picking out the session id."""
    texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    output = "\n".join(texts)
    session_id = None
    # mcp 2.x uses snake_case field names; fall back to 1.x camelCase.
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        session_id = structured.get("session_id") or structured.get("sessionId")
        if not output:
            output = json.dumps(structured, ensure_ascii=False)
    if not session_id:
        found = _SESSION_RE.findall(output)
        if found:
            session_id = found[-1]
    return ExecResult(output=output, session_id=session_id, is_error=bool(getattr(result, "is_error", getattr(result, "isError", False))))


class AgyBridgeExecutor:
    """Runs steps on Antigravity via the agy-bridge MCP server's `delegate` tool.

    Use as an async context manager so the MCP subprocess stays up for the
    whole task:

        async with AgyBridgeExecutor(["node", "/path/to/agy-bridge/index.js"]) as ex:
            await ex.run("...", cwd="/my/project")
    """

    def __init__(self, command: list[str], model: str | None = None, timeout_s: float = 1800):
        if not command:
            raise ValueError(
                "AGY_BRIDGE_COMMAND is not set. Point it at the command that starts "
                "your agy-bridge MCP server, e.g. AGY_BRIDGE_COMMAND='node /path/to/agy-bridge/index.js'"
            )
        self.params = StdioServerParameters(command=command[0], args=command[1:],
                                            # the bridge has its own limit (10 minutes unless told otherwise)
                                            env={"AGY_TIMEOUT": str(max(1, int(timeout_s)))})
        self.model = model
        self.timeout_s = timeout_s  # agy runs can take many minutes
        self._stack: AsyncExitStack | None = None
        self.session: ClientSession | None = None

    async def __aenter__(self) -> "AgyBridgeExecutor":
        self._stack = AsyncExitStack()
        read, write = await self._stack.enter_async_context(stdio_client(self.params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        return self

    async def __aexit__(self, *exc) -> None:
        if self._stack:
            await self._stack.aclose()

    async def _call(self, tool: str, args: dict) -> ExecResult:
        assert self.session, "use AgyBridgeExecutor as an async context manager"
        if self.model:
            args["model"] = self.model
        try:
            result = await self.session.call_tool(tool, args, read_timeout_seconds=self.timeout_s + BRIDGE_GRACE)
        except Exception as e:  # transport or server error: report it, don't crash the run
            return ExecResult(output=f"{type(e).__name__}: {e}", is_error=True)
        return _parse_tool_result(result)

    async def tool_names(self) -> list[str]:
        assert self.session, "use AgyBridgeExecutor as an async context manager"
        result = await self.session.list_tools()
        return [t.name for t in result.tools]

    async def run(self, prompt: str, cwd: str | None) -> ExecResult:
        args = {"prompt": prompt}
        if cwd:
            args["cwd"] = cwd
        return await self._call("delegate", args)

    async def follow_up(self, session_id: str, question: str, cwd: str | None) -> ExecResult:
        args = {"session_id": session_id, "question": question}
        if cwd:
            args["cwd"] = cwd
        return await self._call("follow_up", args)


class MockExecutor:
    """Pretends to be Antigravity. Replies come from a script, or echo the prompt."""

    def __init__(self, replies: list[str] | None = None):
        self.replies = list(replies or [])
        self.calls: list[tuple[str, str]] = []

    async def __aenter__(self) -> "MockExecutor":
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    def _next(self, prompt: str) -> str:
        return self.replies.pop(0) if self.replies else f"[mock] done: {prompt[:200]}"

    async def run(self, prompt: str, cwd: str | None) -> ExecResult:
        self.calls.append(("run", prompt))
        return ExecResult(output=self._next(prompt), session_id=f"mock-{len(self.calls)}")

    async def follow_up(self, session_id: str, question: str, cwd: str | None) -> ExecResult:
        self.calls.append(("follow_up", question))
        return ExecResult(output=self._next(question), session_id=session_id)
