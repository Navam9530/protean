"""Starting a family's MCP server, or reaching an external one: to see that it answers (`probe`),
or to hold a session with it while a chat runs (`session`).

The official SDK speaks the protocol, in both eras: it asks the new way (`server/discover`) first
and falls back to the `initialize` handshake. Its error messages are thin (a 401 and a 500 read
the same, a crash is "Connection closed"), so what went wrong is worked out here from what was seen
on the way: the last output of the server, the first line on stdout that was not protocol, and for
a remote server one more request of our own to read the status. Tools are listed, never called.

A server that does not pass raises `Failure`: the field of its entry to point at, and a message.
"""

import asyncio
import contextlib
import json
import socket
import ssl
import tempfile
from collections import deque
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx2
from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT, Implementation
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from mcp import Client, StdioServerParameters
from mcp.client.auth import OAuthFlowError, OAuthRegistrationError, OAuthTokenError
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from protean import config
from protean.core import ports
from protean.family.schemas import McpEntry, local_url
from protean.runtime import processes, shell
from protean.runtime.mcp import oauth
from protean.runtime.mcp.failure import Failure

SLOW_START = (
    " If it downloads packages on its first run, run the command once in a terminal "
    "and save again."
)


class _Exited(Exception):
    """The program Protean started ended with an error before it listened."""

    def __init__(self, code: int | None) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Described:
    """A tool as the server lists it: for showing, never stored."""

    name: str
    description: str
    schema: dict[str, Any]  # its input, as JSON Schema


@dataclass
class Probed:
    era: str  # "modern 2026-07-28" or "legacy 2025-11-25"
    server: str | None  # what the server calls itself: "name 1.2.3"
    tools: list[str] | None  # None when the server has no tools to list
    note: str | None = None  # something worth a warning
    described: list[Described] = field(
        default_factory=list
    )  # `tools`, with what they take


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


async def inspect(client: Client) -> Probed:
    version = client.protocol_version
    era = "modern" if version in MODERN_PROTOCOL_VERSIONS else "legacy"
    info = client.server_info
    tools = None
    described: list[Described] = []
    if client.server_capabilities.tools is not None:
        tools, cursor = [], None
        for _ in range(100):  # a server whose pages never end cannot hold the check
            page = await client.list_tools(cursor=cursor)
            tools += [tool.name for tool in page.tools]
            described += [
                Described(t.name, t.description or "", dict(t.input_schema or {}))
                for t in page.tools
            ]
            cursor = page.next_cursor
            if not cursor:
                break
    return Probed(
        f"{era} {version}",
        f"{info.name} {info.version}" if info else None,
        tools,
        described=described,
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
                    return await inspect(c)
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


async def _listening(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 1)
    except OSError, TimeoutError:
        return False
    writer.close()
    return True


def _metadata_url(mcp: McpEntry) -> str | None:
    """Where the entry says to read the sign-in server's metadata (`oauth.authServerMetadataUrl`)."""
    return mcp.oauth.auth_server_metadata_url if mcp.oauth else None


@contextlib.asynccontextmanager
async def _http_session(
    url: str,
    headers: dict[str, str],
    auth: httpx2.Auth | None,
    metadata_url: str | None,
) -> AsyncGenerator[Client]:
    """A session with the server at `url`. With an `auth` (a sign-in) the requests carry its
    token, what it asks of the network is checked (see `oauth.request_guard`), the entry's
    headers go along on what is asked of the server's own address, and the sign-in server's
    metadata is read at `metadata_url` when there is one (`oauth.metadata_at`)."""
    # no read timeout: a tool call may be quiet for long, and each request has its own limit
    timeout = httpx2.Timeout(config.MCP_START_TIMEOUT, read=None)
    hooks = (
        {
            "request": [oauth.metadata_at(metadata_url), oauth.request_guard(url)],
            "response": [oauth.response_watch(url)],
        }
        if auth
        else {}
    )
    sent = oauth.sending(headers) if auth else None
    try:
        async with (
            httpx2.AsyncClient(
                headers=headers, timeout=timeout, auth=auth, event_hooks=hooks
            ) as http,
            _client(streamable_http_client(url, http_client=http)) as c,
        ):
            yield c
    finally:
        if sent is not None:
            oauth.stop_sending(sent)


async def handshake(
    url: str,
    headers: dict[str, str],
    auth: httpx2.Auth | None = None,
    metadata_url: str | None = None,
) -> Probed:
    """Connect to the server at `url` and list its tools (see `_http_session`)."""
    # With an auth, this one connection is steps 3-7 (no token, the 401, the metadata, registering),
    # then 8-9 and 13-14 through the auth's browser step, and 16 (the token on every request). Or,
    # when the sign-in is already kept, only R1 (renewing) if the token ended or was rejected.
    for again in (True, False):
        try:
            async with _http_session(url, headers, auth, metadata_url) as c:
                return await inspect(c)
        except (Exception, BaseExceptionGroup) as exc:
            if not oauth.find(exc, oauth.Renewed):
                raise
            if not again:  # a renewed sign-in the server does not take either
                raise oauth.NeedsSignIn(None, again=True) from None
    raise AssertionError("unreachable")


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


async def _status_of(url: str, headers: dict[str, str]) -> httpx2.Response | None:
    """One request of our own, to read what the SDK's message hides: the status."""
    ask = {
        **headers,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    try:
        async with httpx2.AsyncClient(timeout=10, follow_redirects=False) as client:
            return await client.post(url, headers=ask, json=_DISCOVER)
    except httpx2.HTTPError:
        return None


async def _offers_sign_in(url: str, response: httpx2.Response) -> bool:
    """Whether the server that answered 401 offers a sign-in (OAuth): its answer points at the
    metadata of its protected resource, or that metadata is at the addresses the spec names."""
    if "resource_metadata" in response.headers.get("www-authenticate", "").lower():
        return True
    parts = urlsplit(url)
    root = f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource"
    found = [root + parts.path] if parts.path not in ("", "/") else []
    try:
        async with httpx2.AsyncClient(timeout=10, follow_redirects=False) as client:
            for where in [*found, root]:
                said = await client.get(where)
                if said.status_code == 200 and "authorization_servers" in said.text:
                    return True
    except httpx2.HTTPError:
        pass
    return False


def _explain_status(
    response: httpx2.Response,
    url: str,
    headers: dict[str, str],
    signs_in: bool = False,
) -> Failure:
    status = response.status_code
    said = _said(response.text)
    if status == 401:
        sent = any(name.lower() == "authorization" for name in headers)
        if sent:
            message = "Answered 401: the Authorization value was not accepted."
        elif signs_in:
            return Failure(
                "oauth",
                "Answered 401: this server needs a sign-in. Use Sign in on the server.",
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
            "path", f"Answered 404: nothing is at {url} (is the path right?).{said}"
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
    if needs := oauth.find(exc, oauth.NeedsSignIn):
        return Failure("oauth", str(needs))
    if blocked := oauth.find(exc, oauth.Blocked):
        return Failure("url", str(blocked))
    if wrong := oauth.find(exc, oauth.SignInError):
        return Failure("oauth", str(wrong))
    if sdk := oauth.find(
        exc, (OAuthFlowError, OAuthRegistrationError, OAuthTokenError)
    ):
        return Failure("oauth", f"The sign-in did not work: {sdk}")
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
            signs_in = response.status_code == 401 and await _offers_sign_in(
                url, response
            )
            failure = _explain_status(response, url, headers, signs_in)
            failure.message += _output(tail)
            return failure
        return Failure("url", f"The server answered with an error: {leaf.message}")
    return Failure("url", f"{type(leaf).__name__}: {leaf}{_output(tail)}")


def _placed(mcp: McpEntry, failed: Failure) -> Failure:
    """Point a failure to reach `mcp` at a field its entry has: a server Protean starts has a port
    and a path, any other a url."""
    if mcp.managed_by == "external":
        failed.field = "url" if failed.field == "path" else failed.field
    else:
        failed.field = "port" if failed.field == "url" else failed.field
    return failed


async def _external(
    mcp: McpEntry, headers: dict[str, str], auth: httpx2.Auth | None
) -> Probed:
    assert mcp.url
    try:
        async with asyncio.timeout(config.MCP_START_TIMEOUT):
            return await handshake(mcp.url, headers, auth, _metadata_url(mcp))
    except TimeoutError:
        raise Failure(
            "url", f"No answer from {mcp.url} within {config.MCP_START_TIMEOUT} s."
        ) from None
    except (Exception, BaseExceptionGroup) as exc:
        if isinstance(_leaf(exc), asyncio.CancelledError):
            raise
        raise _placed(mcp, await _explain_http(exc, mcp.url, headers, [])) from None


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


def _no_answer(
    mcp: McpEntry, proc: asyncio.subprocess.Process, tail: deque[str]
) -> str:
    running = "the server is running" if proc.returncode is None else "it ended"
    asked = f"port {mcp.port}" if mcp.port else f"the port in {(mcp.args or [])[-2]}"
    return (
        f"Nothing answered at {mcp.url} within {config.MCP_START_TIMEOUT} s, "
        f"though {running}. Does it listen on {asked}?"
        f"{SLOW_START}{_output(tail)}"
    )


def started(mcp: McpEntry, env: dict[str, str]) -> McpEntry:
    """A harness-managed http entry as it is started now: with its address and, when it fixes no
    port, a free one that the server is told with `--port <number>` after its own arguments (a
    `port` variable in `env`, its serverEnv, renames the flag). Any other entry comes back as it
    is."""
    if mcp.managed_by != "harness" or mcp.transport != "http":
        return mcp
    port, args = mcp.port, mcp.args or []
    if port is None:
        port = ports.free_port()
        flag = env.get(config.MCP_PORT_FLAG, config.MCP_PORT_FLAG)
        args = [*args, f"--{flag}", str(port)]
    return mcp.model_copy(update={"args": args, "url": local_url(port, mcp.path)})


@contextlib.asynccontextmanager
async def serving(
    mcp: McpEntry, folder: Path, env: dict[str, str]
) -> AsyncGenerator[tuple[asyncio.subprocess.Process, deque[str], float]]:
    """Start the server of a harness-managed http entry, wait until it listens, and stop it (with
    everything it started) afterwards. Gives the process, its last lines of output, and the time the
    server's start-up budget ends (`asyncio.timeout_at`), for what is done with it. Raises
    `Failure` when it does not start. `mcp` is as `started` gave it."""
    assert mcp.command and mcp.url
    host, port = address(mcp.url)
    if await _listening(host, port):
        raise Failure(
            "port",
            f"Something is already listening on {host}:{port}, so the server cannot start "
            "there. Stop it, or use another port (here and in the arguments).",
        )
    async with processes.running([mcp.command, *(mcp.args or [])], folder, env) as (
        proc,
        tail,
    ):
        deadline = asyncio.get_running_loop().time() + config.MCP_START_TIMEOUT
        try:
            async with asyncio.timeout_at(deadline):
                await _until_listening(proc, host, port)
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
            raise Failure("port", _no_answer(mcp, proc, tail)) from None
        yield proc, tail, deadline


async def _http(
    mcp: McpEntry,
    folder: Path,
    env: dict[str, str],
    headers: dict[str, str],
    auth: httpx2.Auth | None,
) -> Probed:
    assert mcp.url
    async with serving(mcp, folder, env) as (proc, tail, deadline):
        try:
            async with asyncio.timeout_at(deadline):
                probed = await handshake(mcp.url, headers, auth, _metadata_url(mcp))
        except TimeoutError:
            raise Failure("port", _no_answer(mcp, proc, tail)) from None
        except (Exception, BaseExceptionGroup) as exc:
            if isinstance(_leaf(exc), asyncio.CancelledError):
                raise
            raise _placed(
                mcp, await _explain_http(exc, mcp.url, headers, list(tail))
            ) from None
        if proc.returncode == 0:
            probed.note = (
                "The start command ended but the server answers: it runs outside "
                "Protean's control, and was left running."
            )
        return probed


# ---- a session held while a chat runs ----------------------------------------------------------------------


@contextlib.asynccontextmanager
async def session(
    mcp: McpEntry,
    folder: Path,
    env: dict[str, str],
    headers: dict[str, str],
    auth: httpx2.Auth | None = None,
) -> AsyncGenerator[tuple[Client, asyncio.Future | None]]:
    """A session with the server of `mcp` (as `started` gave it), started in `folder` with `env` when
    Protean runs it, and held while the caller stays. Gives the client, and for a server that
    Protean runs over http a future that is done when its program ends. Raises `Failure` when it
    cannot be opened; it must be entered and left in one task."""
    opened = False
    if mcp.managed_by == "external":
        assert mcp.url
        for again in (True, False):
            try:
                async with asyncio.timeout(config.MCP_START_TIMEOUT) as limit:
                    async with _http_session(
                        mcp.url, headers, auth, _metadata_url(mcp)
                    ) as c:
                        limit.reschedule(None)  # open: what follows is not starting it
                        opened = True
                        yield c, None
                return
            except (Exception, BaseExceptionGroup) as exc:
                if opened or isinstance(_leaf(exc), asyncio.CancelledError):
                    raise
                if oauth.find(exc, oauth.Renewed):
                    if again:
                        continue
                    exc = oauth.NeedsSignIn(None, again=True)
                if isinstance(exc, TimeoutError):
                    message = (
                        f"No answer from {mcp.url} within {config.MCP_START_TIMEOUT} s."
                    )
                    raise Failure("url", message) from None
                raise _placed(
                    mcp, await _explain_http(exc, mcp.url, headers, [])
                ) from None
        return
    assert mcp.command
    gap = await asyncio.to_thread(shell.lookup, [mcp.command], folder, env)
    if gap:
        raise Failure("command", gap)
    if mcp.transport == "stdio":
        params = StdioServerParameters(
            command=mcp.command, args=mcp.args or [], env=env, cwd=folder
        )
        strays: list[str] = []
        with tempfile.TemporaryFile("a+") as errlog:
            try:
                async with asyncio.timeout(config.MCP_START_TIMEOUT) as limit:
                    async with _client(
                        stdio_client(params, errlog=errlog), strays
                    ) as c:
                        limit.reschedule(None)
                        opened = True
                        yield c, None
            except (Exception, BaseExceptionGroup) as exc:
                if opened or isinstance(_leaf(exc), asyncio.CancelledError):
                    raise
                errlog.seek(0)
                tail = errlog.read().splitlines()[-config.STDERR_LINES :]
                raise _explain_stdio(exc, mcp.command, tail, strays) from None
        return
    assert mcp.url
    async with serving(mcp, folder, env) as (proc, tail, deadline):
        exited = asyncio.ensure_future(proc.wait())
        try:
            async with asyncio.timeout_at(deadline) as limit:
                async with _http_session(
                    mcp.url, headers, auth, _metadata_url(mcp)
                ) as c:
                    limit.reschedule(None)
                    opened = True
                    yield c, exited
        except (Exception, BaseExceptionGroup) as exc:
            if opened or isinstance(_leaf(exc), asyncio.CancelledError):
                raise
            if isinstance(exc, TimeoutError):
                raise Failure("port", _no_answer(mcp, proc, tail)) from None
            raise _placed(
                mcp, await _explain_http(exc, mcp.url, headers, list(tail))
            ) from None
        finally:
            exited.cancel()


# ---- the entry points -------------------------------------------------------------------------------------


async def probe(
    mcp: McpEntry,
    folder: Path,
    env: dict[str, str],
    headers: dict[str, str],
    auth: httpx2.Auth | None = None,
) -> Probed:
    """Reach the server of `mcp`, started in `folder` with `env` when Protean starts it, with
    `headers` (and `auth`, a sign-in) when it is reached by an address. Raises `Failure` when it
    does not answer."""
    for name, value in headers.items():
        if any(c in value for c in "\r\n\0"):
            raise Failure(
                "clientHeaders",
                f"The value of {name} has a line break in it (pasted with a trailing newline?).",
            )
    if mcp.managed_by == "external":
        return await _external(mcp, headers, auth)
    assert mcp.command
    gap = await asyncio.to_thread(shell.lookup, [mcp.command], folder, env)
    if gap:
        raise Failure("command", gap)
    if mcp.transport == "stdio":
        return await _stdio(mcp, folder, env)
    return await _http(mcp, folder, env, headers, auth)


async def sign_in(
    mcp: McpEntry,
    folder: Path,
    env: dict[str, str],
    headers: dict[str, str],
    auth: httpx2.Auth,
) -> Probed:
    """Connect while a person may have to sign in, in a browser, meanwhile (the `auth` asks them
    through `oauth.Session`). A server Protean starts gets the usual time to start; the connection
    only the time the person is given (`config.OAUTH_SIGNIN_TIMEOUT`). Raises `Failure`."""
    assert mcp.url

    async def connect(tail: list[str]) -> Probed:
        try:
            async with asyncio.timeout(config.OAUTH_SIGNIN_TIMEOUT):
                return await handshake(mcp.url or "", headers, auth, _metadata_url(mcp))
        except TimeoutError:
            minutes = f"{config.OAUTH_SIGNIN_TIMEOUT / 60:g}"
            raise Failure(
                "oauth", f"The sign-in was not finished within {minutes} minutes."
            ) from None
        except (Exception, BaseExceptionGroup) as exc:
            if isinstance(_leaf(exc), asyncio.CancelledError):
                raise
            failed = await _explain_http(exc, mcp.url or "", headers, tail)
            raise _placed(mcp, failed) from None

    if mcp.managed_by == "external":
        return await connect([])
    async with serving(mcp, folder, env) as (_, tail, _):
        return await connect(list(tail))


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
