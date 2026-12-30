"""The chats that are running or being watched, held in memory by the runtime, never by an HTTP
request: each agent's waiting messages, its task, what it is saying and running right now, and
whoever is watching; the chat's background commands. Closing a viewer's stream ends only its
viewing."""

import asyncio
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from protean import config
from protean.chat import chats, index, store
from protean.chat.schemas import EntryData, HarnessData
from protean.core.errors import NOT_FOUND, AppError
from protean.family.schemas import read_family
from protean.providers.generate import Try
from protean.runtime import hooks
from protean.runtime.bash import Command
from protean.runtime.jobs import Job
from protean.runtime.mcp import servers

ROOT = "root"


@dataclass(frozen=True)
class Queued:
    """Something not delivered yet, which wakes its agent: a message to it, or a note that something
    it started has finished."""

    id: str
    text: str
    note: HarnessData | None = None  # a note, as it is written
    background: bool | None = (
        None  # a parent's message: whether its call was in the background
    )
    reply: asyncio.Future | None = (
        None  # who waits for the reply of the turn that reads it
    )


class Viewer:
    """Someone watching an agent: events wait here until their stream sends them."""

    def __init__(self) -> None:
        self.events: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(config.EVENT_QUEUE)
        self.behind = False  # too slow: its stream is closed, to be opened again

    def send(self, event: str, data: Any) -> None:
        try:
            self.events.put_nowait((event, data))
        except asyncio.QueueFull:
            self.behind = True


@dataclass
class Running:
    """A tool call that is running."""

    call_id: str
    name: str
    args: dict[str, Any]
    command: Command | None = None


@dataclass
class LiveAgent:
    name: str
    template: str | None  # None for the root, which follows the family's current root
    queue: list[Queued] = field(default_factory=list)
    task: asyncio.Task | None = None
    state: str = "idle"  # "active" while its model answers, "waiting" on a tool call
    reply: Try | None = None
    tools: dict[str, Running] = field(default_factory=dict)
    viewers: set[Viewer] = field(default_factory=set)
    note: str = ""  # what to tell it if its task is cancelled
    down: set[str] = field(
        default_factory=set
    )  # MCP servers it was told are not available
    notices: list[HarnessData] = field(default_factory=list)  # to add at the next step
    caller: asyncio.Future | None = None  # waits for the reply of the turn going on
    background: bool = False  # the turn going on has no caller waiting for it
    checked: bool = False  # it was told what did not live to report
    released: bool = False
    held: list[HarnessData] = field(default_factory=list)  # notes while it is stopped
    compact_asked: bool = False  # "Compact now" while it works: done at its next step
    changed: bool = False  # it would be told something else now: "Apply latest"

    def publish(self, event: str, data: Any = None) -> None:
        for viewer in self.viewers:
            viewer.send(event, data)

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.publish("state", state)


@dataclass
class LiveChat:
    id: str
    family: str
    folder: Path
    db: sqlite3.Connection
    agents: dict[str, LiveAgent] = field(default_factory=dict)
    unloading: asyncio.TimerHandle | None = None
    jobs: dict[str, Job] = field(default_factory=dict)  # started while it was open
    opened: int = 0  # the last entry there was when it was opened
    halting: Counter[str] = field(default_factory=Counter)  # a note wakes none of these

    def agent(self, name: str) -> LiveAgent:
        if name not in self.agents:
            row = store.agent(self.db, name)
            if row is None:
                raise AppError(404, NOT_FOUND, f"This chat has no agent “{name}”.")
            template = None if name == ROOT else row.template
            released = row.released is not None
            self.agents[name] = LiveAgent(
                name,
                template,
                released=released,
                state="released" if released else "idle",
            )
        return self.agents[name]

    def record(self, agent: LiveAgent, turn: int, data: EntryData) -> None:
        """Write one entry and show it."""
        agent.publish("entry", store.append(self.db, agent.name, turn, data))

    @property
    def busy(self) -> bool:
        return (
            hooks.running(self.id)
            or any(a.task or a.viewers for a in self.agents.values())
            or any(job.running for job in self.jobs.values())
        )


_chats: dict[str, LiveChat] = {}
_index: sqlite3.Connection | None = None


def index_db() -> sqlite3.Connection:
    global _index
    if _index is None:
        _index = index.open_index()
    return _index


def loaded() -> list[LiveChat]:
    return list(_chats.values())


def get(chat_id: str) -> LiveChat | None:
    """The chat if it is open."""
    return _chats.get(chat_id)


def load(chat_id: str) -> LiveChat:
    """The chat, opened if it was not."""
    if chat := _chats.get(chat_id):
        rest(chat)  # the quiet while starts again
        return chat
    found = index.get(index_db(), chat_id)
    if found is None:
        raise AppError(404, NOT_FOUND, "There is no chat with that id.")
    folder = chats.folder(found.family, found.id)
    db = store.open_chat(folder)
    for row in store.agents(db):  # a temporary one that was cut off never runs again
        if not row.persistent and row.released is None:
            store.release(db, row.name)
    chat = _chats[chat_id] = LiveChat(
        found.id, found.family, folder, db, opened=store.last_seq(db)
    )
    rest(chat)
    return chat


def create(family: str, title: str) -> LiveChat:
    """A new chat of a saved family."""
    folder = config.FAMILIES_DIR / family
    if not (folder / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no saved family named “{family}”.")
    root = read_family(folder).agents
    return load(chats.create(index_db(), family, root.id, title).id)


def rest(chat: LiveChat) -> None:
    """Close the chat after a quiet while, unless something uses or watches it meanwhile."""
    _keep(chat)
    if not chat.busy:
        loop = asyncio.get_running_loop()
        chat.unloading = loop.call_later(config.CHAT_UNLOAD_SECONDS, _unload, chat.id)


def _keep(chat: LiveChat) -> None:
    if chat.unloading:
        chat.unloading.cancel()
        chat.unloading = None


def _unload(chat_id: str) -> None:
    chat = _chats.get(chat_id)
    if chat and not chat.busy:
        del _chats[chat_id]
        chat.db.close()
        servers.release_later(chat_id)


def close_all() -> None:
    """Close every chat and the index (their agents have been stopped)."""
    global _index
    for chat in _chats.values():
        _keep(chat)
        chat.db.close()
    _chats.clear()
    if _index:
        _index.close()
        _index = None
