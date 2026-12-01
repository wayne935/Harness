"""A tiny stand-in for the agy-bridge MCP server, used to test the real MCP wiring."""

from mcp.server.mcpserver import MCPServer

server = MCPServer("fake-agy-bridge")


@server.tool()
def delegate(prompt: str, cwd: str = "", model: str = "") -> str:
    return f"did: {prompt}\nsession_id: sess-123"


@server.tool()
def follow_up(session_id: str, question: str, cwd: str = "", model: str = "") -> str:
    return f"followed up on {session_id}: {question}"


if __name__ == "__main__":
    server.run()
