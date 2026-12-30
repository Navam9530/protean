"""The MCP servers chats use while they run: started or reached when first needed, and kept as long
as their scope says: `instance`, one for each agent instance; `chat`, one for each chat, shared by
an agent's instances; `all`, one for the family, shared by its chats. A server reached by an address
is one session for each chat.

Each is held open by a task of its own, as the SDK's sessions must be entered and left by one.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import httpx2

from protean import config
from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime.mcp import launch, oauth
from protean.runtime.mcp.failure import Failure

log = logging.getLogger(__name__)

Key = tuple[str, str, str, str]  # family, agent, server, what shares it


class ServerGone(Exception):
    """The server ended, or could no longer be reached, during a call."""


@dataclass(frozen=True)
class Spec:
    """A server of an agent of a saved family, with this device's values for it."""

    family: str
    agent: str  # its id in the family
    entry: McpEntry
    given: values.McpValues
    folder: Path  # the family's

    def key(self, chat_id: str, instance: str) -> Key:
        entry = self.entry
        if entry.managed_by == "external":
            owner = chat_id
        else:
            scope = entry.scope or ("all" if entry.port else config.DEFAULT_MCP_SCOPE)
            owner = {"instance": f"{chat_id}/{instance}", "chat": chat_id, "all": ""}[
                scope
            ]
        return (self.family, self.agent, entry.id, owner)


class Server:
    def __init__(self, spec: Spec) -> None:
        self.spec = spec
        self.ended = False  # it was open, and ended though nothing closed it
        self._secrets: list[str] = []
        self._client: Any = None
        self._task: asyncio.Task | None = None
        self._closing = asyncio.Event()
        self._lock = asyncio.Lock()

    @property
    def open(self) -> bool:
        return self._client is not None

    def hide(self, text: str) -> str:
        """A message with what the family keeps secret for this server taken out."""
        given = self.spec.given
        hidden = [
            *self._secrets,
            *given.client_headers.values(),
            *given.server_env.values(),
        ]
        for value in sorted(hidden, key=len, reverse=True):
            if len(value) >= 4:
                text = text.replace(value, "***")
        return text

    async def client(self) -> Any:
        """The SDK's client, opening the session first if it is not open. Raises `Failure`."""
        async with self._lock:
            if self._client is None:
                await self._open()
            return self._client

    async def tools(self) -> list:
        from protean.runtime.mcp import client as mcp

        client = await self.client()
        return (await mcp.inspect(client)).described

    async def call(self, name: str, args: dict[str, Any], timeout: float) -> Any:
        """The `CallToolResult` of a call. Raises `Failure` when the server cannot be started,
        `ServerGone` when it ends during the call, and what the SDK raises otherwise."""
        for again in (True, False):
            client = await self.client()
            try:
                return await client.call_tool(name, args, read_timeout_seconds=timeout)
            except (Exception, BaseExceptionGroup) as exc:
                if again and oauth.find(exc, oauth.Renewed):
                    await self.close()
                    continue
                if not _gone(exc) and self._client is client:
                    raise
                await self.close()
                raise ServerGone(str(exc)) from exc
        raise AssertionError("unreachable")

    async def close(self) -> None:
        async with self._lock:
            await self._shut()

    async def _open(self) -> None:
        self.ended = False
        self._closing = asyncio.Event()
        ready = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._hold(ready, self._closing))
        try:
            await asyncio.shield(ready)
        except asyncio.CancelledError:  # stopped while it was starting
            self._task.cancel()
            await self._shut()
            raise

    async def _hold(self, ready: asyncio.Future, closing: asyncio.Event) -> None:
        from protean.runtime.mcp import client as mcp

        spec = self.spec
        try:
            made = await launch.prepare(
                "family",
                spec.family,
                spec.agent,
                spec.entry,
                spec.given,
                spec.folder,
                self._secrets,
            )
            async with mcp.session(
                made.entry, made.folder, made.env, made.headers, made.auth
            ) as (client, ended):
                self._client = client
                ready.set_result(None)
                closed = asyncio.ensure_future(closing.wait())
                try:
                    await asyncio.wait(
                        [f for f in (closed, ended) if f],
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    closed.cancel()
        except Failure as failed:
            failed.message = self.hide(failed.message)
            if not ready.done():
                ready.set_exception(failed)
        except (Exception, BaseExceptionGroup) as exc:  # noqa: BLE001 - said, or logged
            said = self.hide(f"{type(exc).__name__}: {exc}")
            if not ready.done():
                ready.set_exception(
                    Failure("command", f"It could not be started: {said}")
                )
            elif not closing.is_set():
                log.warning("The MCP server %s ended: %s", spec.entry.id, said)
        finally:
            if ready.done() and not closing.is_set():
                self.ended = True
            self._client = None
            if not ready.done():
                ready.cancel()

    async def _shut(self) -> None:
        self._closing.set()
        task, self._task = self._task, None
        self._client = None
        if task and not task.done():
            done, _ = await asyncio.wait([task], timeout=config.STOP_GRACE * 2)
            if not done:
                task.cancel()
                await asyncio.wait([task])
        if task and task.done() and not task.cancelled():
            task.exception()  # seen: the ready future told whoever waited


def _gone(exc: BaseException) -> bool:
    """Whether a call failed because the server is no longer there."""
    from mcp.shared.exceptions import MCPError
    from mcp_types import CONNECTION_CLOSED

    if found := oauth.find(exc, MCPError):
        return found.code == CONNECTION_CLOSED
    if oauth.find(exc, httpx2.TimeoutException):
        return False
    return bool(
        oauth.find(
            exc,
            (
                httpx2.TransportError,
                anyio.ClosedResourceError,
                anyio.BrokenResourceError,
            ),
        )
    )


# ---- who uses which ---------------------------------------------------------------------------------------

_servers: dict[Key, Server] = {}
_users: dict[Key, set[str]] = {}  # the chats using each
_closing: set[asyncio.Task] = set()


def server(spec: Spec, chat_id: str, instance: str) -> Server:
    """The server an agent instance uses for `spec`; one that changed replaces the old one."""
    key = spec.key(chat_id, instance)
    found = _servers.get(key)
    if found is None or found.spec != spec:
        if found:
            _later(found.close())
        found = _servers[key] = Server(spec)
    _users.setdefault(key, set()).add(chat_id)
    return found


def existing(spec: Spec, chat_id: str, instance: str) -> Server | None:
    return _servers.get(spec.key(chat_id, instance))


def _later(closing: Any) -> None:
    task = asyncio.ensure_future(closing)
    _closing.add(task)
    task.add_done_callback(_closing.discard)


async def release_instance(chat_id: str, instance: str) -> None:
    """An instance is gone: the servers it had to itself (scope `instance`) are closed."""
    owner = f"{chat_id}/{instance}"
    gone = [_servers.pop(key) for key in list(_servers) if key[3] == owner]
    for key in [key for key in _users if key[3] == owner]:
        del _users[key]
    await asyncio.gather(*(s.close() for s in gone))


def release_later(chat_id: str) -> None:
    _later(release(chat_id))


async def release(chat_id: str) -> None:
    """A chat stops using its servers: those no other chat uses are closed."""
    gone = []
    for key, users in list(_users.items()):
        users.discard(chat_id)
        if not users:
            del _users[key]
            if found := _servers.pop(key, None):
                gone.append(found)
    await asyncio.gather(*(s.close() for s in gone))


async def close_all() -> None:
    gone = list(_servers.values())
    _servers.clear()
    _users.clear()
    await asyncio.gather(*(s.close() for s in gone))
    with contextlib.suppress(Exception):
        await asyncio.gather(*_closing)
