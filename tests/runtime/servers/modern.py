"""An MCP server built with the official SDK, which speaks the new protocol era as well as the
old one, for tests. stdio, or http when given `--port N` (at /mcp)."""

import sys

from mcp.server.mcpserver import MCPServer

server = MCPServer("modern", version="2.0")


@server.tool()
def add(a: int, b: int) -> int:
    return a + b


@server.tool()
def echo(text: str) -> str:
    return text


if "--port" in sys.argv:
    server.run(
        "streamable-http",
        host="127.0.0.1",
        port=int(sys.argv[sys.argv.index("--port") + 1]),
    )
else:
    server.run("stdio")
