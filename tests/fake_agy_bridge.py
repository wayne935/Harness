"""A tiny stand-in for the agy-bridge MCP server, used to test the real MCP wiring."""

import os

from mcp.server.mcpserver import MCPServer

server = MCPServer("fake-agy-bridge")


@server.tool()
def delegate(prompt: str, cwd: str = "", model: str = "") -> str:
    # the same last line as the real agy-bridge (0.3.1 to 0.5.0)
    return (f"did: {prompt}\ntimeout: {os.environ.get('AGY_TIMEOUT')}\n\n---\n"
            "[agy-bridge] model: fake | session: sess-123 (use follow_up to continue)")


@server.tool()
def follow_up(session_id: str, question: str, cwd: str = "", model: str = "") -> str:
    return f"followed up on {session_id}: {question}"


if __name__ == "__main__":
    server.run()
