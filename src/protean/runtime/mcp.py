"""Starting a family's MCP server, or reaching an external one, to see that it answers.

The official SDK speaks the protocol, in both eras: it asks the new way (`server/discover`) first
and falls back to the `initialize` handshake. Its error messages are thin (a 401 and a 500 read
the same, a crash is "Connection closed"), so what went wrong is worked out here from what was seen
on the way: the last output of the server, the first line on stdout that was not protocol, and for
a remote server one more request of our own to read the status. Tools are listed, never called.

A server that does not pass raises `Failure`: the field of its entry to point at, and a message.
"""

import asyncio
import ipaddress
import json
import socket
import ssl
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT, Implementation
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from protean import config
from protean.family.schemas import McpEntry
from protean.runtime import processes, shell

SLOW_START = (
    " If it downloads packages on its first run, run the command once in a terminal "
    "and save again."
)


class Failure(Exception):
    """A server that did not pass: the field of its entry to point at, and what to tell the person."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


class _Exited(Exception):
    """The program Protean started ended with an error before it listened."""

    def __init__(self, code: int | None) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Probed:
    era: str  # "modern 2026-07-28" or "legacy 2025-11-25"
    server: str | None  # what the server calls itself: "name 1.2.3"
    tools: list[str] | None  # None when the server has no tools to list
    note: str | None = None  # something worth a warning


def _output(lines: Iterable[str]) -> str:
    lines = list(lines)
    return "\nLast output:\n" + "\n".join(lines) if lines else ""


def _leaf(exc: BaseException) -> BaseException:
    """The error inside the groups of errors that the SDK's task groups wrap it in."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return exc


def _chain(exc: BaseException | None) -> list[BaseException]:
    found: list[BaseException] = []
    while exc is not None and exc not in found:
        found.append(exc)
        exc = exc.__cause__ or exc.__context__
    return found


async def _inspect(client: Client) -> Probed:
    version = client.protocol_version
    era = "modern" if version in MODERN_PROTOCOL_VERSIONS else "legacy"
    info = client.server_info
    tools = None
    if client.server_capabilities.tools is not None:
        tools, cursor = [], None
        for _ in range(100):  # a server whose pages never end cannot hold the check
            page = await client.list_tools(cursor=cursor)
            tools += [tool.name for tool in page.tools]
            cursor = page.next_cursor
            if not cursor:
                break
    return Probed(
        f"{era} {version}", f"{info.name} {info.version}" if info else None, tools
    )


def _client(transport: Any, strays: list[str] | None = None) -> Client:
    async def on_message(message: Any) -> None:
        if strays is not None and isinstance(message, Exception) and not strays:
            strays.append(_stray_line(message))

    return Client(
        transport,
        # two tries share the budget: a server that ignores the first (new-style) request still
        # has time for the handshake
        read_timeout_seconds=config.MCP_START_TIMEOUT / 2,
        message_handler=on_message,
        client_info=Implementation(name="protean", version=config.VERSION),
    )


def _stray_line(error: Exception) -> str:
    """The line a server printed on stdout that was not a protocol message."""
    errors = getattr(error, "errors", None)
    if callable(errors):
        try:
            return str(errors()[0].get("input"))[:300]
        except IndexError, AttributeError, TypeError:
            pass
    return str(error)[:300]


# ---- stdio ----------------------------------------------------------------------------------------


def _timed_out(error: BaseException) -> bool:
    """The SDK's own "no answer in time" (`Request 'initialize' timed out`). A server's error reply
    can carry the same code: the Notion server answers a 401 with -32001, so the words count too."""
    return (
        isinstance(error, MCPError)
        and error.code == REQUEST_TIMEOUT
        and error.message.endswith(" timed out")
    )


def _explain_stdio(
    exc: BaseException, command: str, tail: list[str], strays: list[str]
) -> Failure:
    leaf = _leaf(exc)
    if isinstance(leaf, TimeoutError) or _timed_out(leaf):  # before OSError: it is one
        seen = (
            f"\nIt printed something that is not MCP on stdout: {strays[0]}"
            if strays
            else ""
        )
        return Failure(
            "command",
            f"No answer within {config.MCP_START_TIMEOUT} s.{SLOW_START}{seen}{_output(tail)}",
        )
    if isinstance(leaf, PermissionError):
        return Failure("command", f"`{command}` is not executable.")
    if isinstance(leaf, OSError):
        return Failure(
            "command",
            f"`{command}` could not be started: {leaf.strerror or leaf} "
            "(a file that is not a program for this system?).",
        )
    if isinstance(leaf, MCPError) and leaf.code == CONNECTION_CLOSED:
        return Failure(
            "command", f"The server stopped before it answered.{_output(tail)}"
        )
    if isinstance(leaf, MCPError):
        return Failure("command", f"The server answered with an error: {leaf.message}")
    return Failure("command", f"{type(leaf).__name__}: {leaf}{_output(tail)}")


async def _stdio(mcp: McpEntry, folder: Path, env: dict[str, str]) -> Probed:
    assert mcp.command
    params = StdioServerParameters(
        command=mcp.command, args=mcp.args or [], env=env, cwd=folder
    )
    strays: list[str] = []
    # the server's own error output, for the message; appended to, so reading never gets in its way
    with tempfile.TemporaryFile("a+") as errlog:

        def tail() -> list[str]:
            errlog.seek(0)
            return errlog.read().splitlines()[-config.STDERR_LINES :]

        try:
            async with asyncio.timeout(config.MCP_START_TIMEOUT):
                async with _client(stdio_client(params, errlog=errlog), strays) as c:
                    return await _inspect(c)
        except (Exception, BaseExceptionGroup) as exc:
            if isinstance(_leaf(exc), asyncio.CancelledError):
                raise
            raise _explain_stdio(exc, mcp.command, tail(), strays) from None


# ---- http: reaching a server by its address ---------------------------------------------------------------


def address(url: str) -> tuple[str, int]:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        host, port = None, 0
    if not host:
        raise Failure("url", f"“{url}” is not a valid address.")
    return host, port


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def _listening(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 1)
    except OSError, TimeoutError:
        return False
    writer.close()
    return True


async def _handshake(url: str, headers: dict[str, str]) -> Probed:
    timeout = httpx2.Timeout(config.MCP_START_TIMEOUT)
    async with httpx2.AsyncClient(headers=headers, timeout=timeout) as http:
        transport = streamable_http_client(url, http_client=http)
        async with _client(transport) as c:
            return await _inspect(c)


_DISCOVER = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "protean", "version": config.VERSION},
    },
}


def _said(text: str) -> str:
    """A server's own words, short, when they are words and not a web page. A JSON-RPC error (what
    MCP servers answer with, even to a 401) is cut down to its message."""
    try:
        text = json.loads(text)["error"]["message"]
    except ValueError, KeyError, TypeError:
        pass
    text = " ".join(str(text).split())
    return f" It said: “{text[:150]}”" if text and not text.startswith("<") else ""


async def _status_of(url: str, headers: dict[str, str]) -> httpx.Response | None:
    """One request of our own, to read what the SDK's message hides: the status."""
    ask = {
        **headers,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            return await client.post(url, headers=ask, json=_DISCOVER)
    except httpx.HTTPError:
        return None


def _explain_status(
    response: httpx.Response, url: str, headers: dict[str, str]
) -> Failure:
    status = response.status_code
    said = _said(response.text)
    asked_for_oauth = "bearer" in response.headers.get("www-authenticate", "").lower()
    if status == 401:
        sent = any(name.lower() == "authorization" for name in headers)
        if sent:
            message = "Answered 401: the Authorization value was not accepted."
        elif asked_for_oauth:
            message = (
                "Answered 401: the server wants a sign-in. Protean does not do an OAuth "
                "sign-in: put a token in an Authorization header."
            )
        else:
            message = (
                "Answered 401: the server wants credentials (an Authorization header?)."
            )
        return Failure("clientHeaders" if headers else "url", message + said)
    if status == 403:
        message = "Answered 403: the credentials are not allowed to use this server."
        return Failure("clientHeaders" if headers else "url", message + said)
    if status == 404:
        return Failure(
            "url", f"Answered 404: nothing is at {url} (is the path right?).{said}"
        )
    if status in (405, 406):
        return Failure(
            "url",
            f"Answered {status}: this address does not take MCP requests. An old "
            f"HTTP+SSE endpoint is not supported.{said}",
        )
    if status == 407:
        return Failure("url", "Answered 407: a proxy wants credentials.")
    if status == 429:
        return Failure(
            "url", f"Answered 429: too many requests. Try again later.{said}"
        )
    if 300 <= status < 400:
        where = response.headers.get("location", "somewhere else")
        return Failure(
            "url",
            f"Redirected to {where}. Only a redirect within the same address is "
            "followed: use the final address.",
        )
    if status >= 500:
        return Failure(
            "url",
            f"Answered {status}: the server has a problem. Try again later.{said}",
        )
    about_the_header = status == 400 and "authoriz" in said.lower()
    return Failure(
        "clientHeaders" if about_the_header and headers else "url",
        f"Answered {status}.{said}",
    )


async def _explain_http(
    exc: BaseException, url: str, headers: dict[str, str], tail: list[str]
) -> Failure:
    leaf = _leaf(exc)
    chain = _chain(leaf)
    host, port = address(url)
    if any(isinstance(e, ssl.SSLError) for e in chain):
        why = next(e for e in chain if isinstance(e, ssl.SSLError))
        detail = getattr(why, "verify_message", None) or getattr(why, "reason", None)
        return Failure(
            "url", f"The certificate of {host} is not trusted: {detail or why}."
        )
    if any(isinstance(e, socket.gaierror) for e in chain):
        return Failure(
            "url",
            f"The name {host} was not found: check the address, and that you are online.",
        )
    if any(isinstance(e, ConnectionRefusedError) for e in chain) or isinstance(
        leaf, httpx2.ConnectError
    ):
        return Failure(
            "url",
            f"Nothing is listening at {host}:{port}: the connection was refused."
            f"{_output(tail)}",
        )
    if isinstance(leaf, httpx2.TimeoutException) or _timed_out(leaf):
        return Failure(
            "url",
            f"No answer from {host} within {config.MCP_START_TIMEOUT} s.{_output(tail)}",
        )
    if isinstance(leaf, MCPError):
        if leaf.message.startswith("Unexpected content type"):
            kind = leaf.message.removeprefix("Unexpected content type:").strip()
            return Failure(
                "url",
                f"{url} answers with {kind}, not MCP (a web page?).{_output(tail)}",
            )
        if leaf.message.startswith("Failed to parse JSON"):
            return Failure(
                "url",
                f"{url} answers with JSON that is not an MCP message.{_output(tail)}",
            )
        response = await _status_of(url, headers)
        if response is not None and response.status_code >= 300:
            failure = _explain_status(response, url, headers)
            failure.message += _output(tail)
            return failure
        return Failure("url", f"The server answered with an error: {leaf.message}")
    return Failure("url", f"{type(leaf).__name__}: {leaf}{_output(tail)}")


async def _external(mcp: McpEntry, headers: dict[str, str]) -> Probed:
    assert mcp.url
    try:
        async with asyncio.timeout(config.MCP_START_TIMEOUT):
            return await _handshake(mcp.url, headers)
    except TimeoutError:
        raise Failure(
            "url", f"No answer from {mcp.url} within {config.MCP_START_TIMEOUT} s."
        ) from None
    except (Exception, BaseExceptionGroup) as exc:
        if isinstance(_leaf(exc), asyncio.CancelledError):
            raise
        raise await _explain_http(exc, mcp.url, headers, []) from None


async def _until_listening(
    proc: asyncio.subprocess.Process, host: str, port: int
) -> None:
    """Return when something listens on host:port. A program that exits with an error first is a
    failure; one that exits cleanly may have left the server running (`docker run -d`), so keep
    waiting."""
    while True:
        if proc.returncode not in (None, 0):
            raise _Exited(proc.returncode)
        if await _listening(host, port):
            return
        await asyncio.sleep(0.2)


async def _http(
    mcp: McpEntry, folder: Path, env: dict[str, str], headers: dict[str, str]
) -> Probed:
    assert mcp.command and mcp.url
    host, port = address(mcp.url)
    if is_loopback(host) and await _listening(host, port):
        raise Failure(
            "url",
            f"Something is already listening on {host}:{port}, so the server cannot start "
            "there. Stop it, or use another port in the URL and in the arguments.",
        )
    async with processes.running([mcp.command, *(mcp.args or [])], folder, env) as (
        proc,
        tail,
    ):
        try:
            async with asyncio.timeout(config.MCP_START_TIMEOUT):
                await _until_listening(proc, host, port)
                probed = await _handshake(mcp.url, headers)
        except _Exited as exited:
            await asyncio.sleep(
                0.1
            )  # let what the program printed on its way out be read
            raise Failure(
                "command",
                f"The server exited with code {exited.code} before it started "
                f"listening.{_output(tail)}",
            ) from None
        except TimeoutError:
            running = "the server is running" if proc.returncode is None else "it ended"
            raise Failure(
                "url",
                f"Nothing answered at {mcp.url} within {config.MCP_START_TIMEOUT} s, "
                f"though {running}. Does it listen on the port in the URL?"
                f"{SLOW_START}{_output(tail)}",
            ) from None
        except (Exception, BaseExceptionGroup) as exc:
            if isinstance(_leaf(exc), asyncio.CancelledError):
                raise
            raise await _explain_http(exc, mcp.url, headers, list(tail)) from None
        if proc.returncode == 0:
            probed.note = (
                "The start command ended but the server answers: it runs outside "
                "Protean's control, and was left running."
            )
        return probed


# ---- the entry points -------------------------------------------------------------------------------------


async def probe(
    mcp: McpEntry, folder: Path, env: dict[str, str], headers: dict[str, str]
) -> Probed:
    """Reach the server of `mcp`, started in `folder` with `env` when Protean starts it, with
    `headers` when it is reached by an address. Raises `Failure` when it does not answer."""
    for name, value in headers.items():
        if any(c in value for c in "\r\n\0"):
            raise Failure(
                "clientHeaders",
                f"The value of {name} has a line break in it (pasted with a trailing newline?).",
            )
    if mcp.managed_by == "external":
        return await _external(mcp, headers)
    assert mcp.command
    gap = await asyncio.to_thread(shell.lookup, [mcp.command], folder, env)
    if gap:
        raise Failure("command", gap)
    if mcp.transport == "stdio":
        return await _stdio(mcp, folder, env)
    return await _http(mcp, folder, env, headers)


Severity = Literal["error", "warning"]


def tool_issues(mcp: McpEntry, tools: list[str]) -> list[tuple[Severity, str, str]]:
    """(severity, field, message) for what `disabledTools` and `toolAliases` say that the tools the
    server lists do not bear out: a name it has not got (a warning: the lists can vary by account)
    and two tools that would end up with one name (an error)."""
    have, disabled, aliases = (
        set(tools),
        mcp.disabled_tools or [],
        mcp.tool_aliases or {},
    )
    found: list[tuple[Severity, str, str]] = []
    for name in disabled:
        if name not in have:
            found.append(
                (
                    "warning",
                    "disabledTools",
                    f"The server has no tool called “{name}”, so disabling it does nothing.",
                )
            )
    for name in aliases:
        if name not in have:
            found.append(
                (
                    "warning",
                    "toolAliases",
                    f"The server has no tool called “{name}”, so this alias does nothing.",
                )
            )
    called: dict[str, str] = {}  # the name the model sees -> the tool
    for tool in tools:
        if tool in disabled:
            continue
        name = aliases.get(tool, tool)
        if name in called:
            found.append(
                (
                    "error",
                    "toolAliases",
                    f"“{called[name]}” and “{tool}” would both be called “{name}”.",
                )
            )
        else:
            called[name] = tool
    return found
