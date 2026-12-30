"""An MCP server for runtime tests: stdio, or http (at /mcp) when given `--port N`."""

import asyncio
import base64
import os
import sys

from mcp.server.mcpserver import Image, MCPServer

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)
server = MCPServer("tools", version="1.0")


@server.tool()
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@server.tool()
def pid() -> int:
    """The server's process id."""
    return os.getpid()


@server.tool()
def picture() -> Image:
    return Image(data=PNG, format="png")


@server.tool()
def env(name: str) -> str:
    return os.environ.get(name, "")


@server.tool()
async def slow(seconds: float) -> str:
    await asyncio.sleep(seconds)
    return "done"


@server.tool()
def die() -> str:
    os._exit(3)


if "--port" in sys.argv:
    server.run(
        "streamable-http",
        host="127.0.0.1",
        port=int(sys.argv[sys.argv.index("--port") + 1]),
    )
else:
    server.run("stdio")
