"""A legacy-era MCP server (the initialize handshake, protocol 2025-06-18), for tests. Standard
library only. It speaks over stdio, or over http when given `--port N`; it answers at /mcp.

    TOOLS        comma-separated tool names to list (default "alpha,beta")
    START_DELAY  seconds to wait before it starts to answer
    PIDFILE      a file to write its process id to
    PAGE         list this many tools at a time, with a cursor to the next page
    SCHEMA       the input schema of every tool, as JSON (default: an object with no properties)
"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOLS = os.environ.get("TOOLS", "alpha,beta").split(",")
if os.environ.get("PIDFILE"):
    with open(os.environ["PIDFILE"], "w") as pidfile:
        pidfile.write(str(os.getpid()))
time.sleep(float(os.environ.get("START_DELAY", "0")))


def reply(message: dict) -> dict | None:
    method, id_ = message.get("method"), message.get("id")
    if id_ is None:  # a notification: nothing to answer
        return None
    if method == "initialize":
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "legacy", "version": "1.0"},
        }
    elif method == "tools/list":
        schema = json.loads(os.environ.get("SCHEMA", '{"type": "object"}'))
        listed = [
            {"name": t, "description": f"Does {t}.", "inputSchema": schema}
            for t in TOOLS
        ]
        result = {"tools": listed}
        page = int(os.environ.get("PAGE", "0"))
        if page:
            start = int((message.get("params") or {}).get("cursor") or 0)
            result = {"tools": listed[start : start + page]}
            if start + page < len(listed):
                result["nextCursor"] = str(start + page)
    else:
        error = {"code": -32601, "message": f"Method not found: {method}"}
        return {"jsonrpc": "2.0", "id": id_, "error": error}
    return {"jsonrpc": "2.0", "id": id_, "result": result}


class Http(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        answer = reply(json.loads(body)) if self.path == "/mcp" else None
        if self.path != "/mcp":
            self.send_response(404)
            self.send_header("content-length", "0")
            self.end_headers()
        elif answer is None:
            self.send_response(202)
            self.send_header("content-length", "0")
            self.end_headers()
        else:
            data = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def do_GET(self) -> None:
        self.send_response(405)
        self.send_header("content-length", "0")
        self.end_headers()

    do_DELETE = do_GET


if "--port" in sys.argv:
    port = int(sys.argv[sys.argv.index("--port") + 1])
    ThreadingHTTPServer(("127.0.0.1", port), Http).serve_forever()
else:
    for line in sys.stdin:
        answer = reply(json.loads(line))
        if answer is not None:
            print(json.dumps(answer), flush=True)
