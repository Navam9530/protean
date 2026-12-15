"""Listening on this machine for the one thing a browser comes back with after a sign-in: the address
the sign-in server sent it to, with the answer in its query. Signing in to an MCP server and signing in
with ChatGPT both end this way."""

import asyncio
from collections.abc import Callable
from urllib.parse import parse_qsl, urlsplit

from protean.core.errors import BUSY, AppError

PAGE = (
    "<!doctype html><meta charset=utf-8><title>Protean</title>"
    "<body style='font:16px system-ui;margin:3em'>"
    "<p><b>{title}</b></p><p>{text}</p></body>"
)
LOCAL_NAMES = ("localhost", "127.0.0.1", "[::1]")


def _reply(status: str, title: str, text: str) -> bytes:
    body = PAGE.format(title=title, text=text).encode()
    head = (
        f"HTTP/1.1 {status}\r\ncontent-type: text/html; charset=utf-8\r\n"
        f"content-length: {len(body)}\r\ncache-control: no-store\r\n"
        "referrer-policy: no-referrer\r\nconnection: close\r\n\r\n"
    )
    return head.encode() + body


async def listen(
    path: str, port: int | None, deliver: Callable[[dict[str, str]], None]
) -> tuple[asyncio.Server, int]:
    """Listen on this machine only, for the browser coming back to `path`; its query goes to
    `deliver`. Anything else (another path, another method, a name for this machine that is not its
    own) is turned away. `port` None: any free one, which is the second thing returned."""

    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            host = next(
                (
                    ln.split(":", 1)[1].strip()
                    for ln in lines[1:]
                    if ln.lower().startswith("host:")
                ),
                "",
            )
            parts = urlsplit(target)
            if host not in {f"{name}:{bound}" for name in LOCAL_NAMES}:
                out = _reply("421 Misdirected Request", "Not for this address", "")
            elif method != "GET" or parts.path != path:
                out = _reply("404 Not Found", "Nothing here", "")
            else:
                deliver(dict(parse_qsl(parts.query)))
                out = _reply(
                    "200 OK",
                    "You can close this tab.",
                    "Go back to Protean: it carries on from here.",
                )
            writer.write(out)
            await writer.drain()
        except (
            OSError,
            ValueError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            TimeoutError,
        ):
            pass  # not a browser, or one that went away: nothing to answer
        finally:
            writer.close()

    bound = 0
    try:
        server = await asyncio.start_server(answer, "127.0.0.1", port or 0)
    except OSError:
        raise AppError(
            409,
            BUSY,
            f"Port {port} is in use. Free it, or choose another callback port.",
        ) from None
    bound = server.sockets[0].getsockname()[1]
    return server, bound
