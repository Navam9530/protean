"""One chat's folder: chat.db (the agent instances, everything that happened in their histories,
and the system prompts and tools they were sent) and the images and PDFs in blobs/.

Entries are only added, never changed. A fork reads its source's entries up to where it was forked
instead of copying them.
"""

import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter

from protean.chat import database
from protean.chat.schemas import (
    ENTRY_TYPES,
    Agent,
    AssistantData,
    CompactEndData,
    CompactStartData,
    EntryData,
    EventData,
    HarnessData,
    Prompt,
    SnapshotData,
    ToolResultData,
    UserData,
)

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE agents (
    name TEXT PRIMARY KEY,
    template TEXT NOT NULL,
    parent TEXT,
    persistent INTEGER NOT NULL,
    forked_from TEXT,
    forked_seq INTEGER,
    created INTEGER NOT NULL,
    released INTEGER
);
CREATE TABLE entries (
    seq INTEGER PRIMARY KEY,
    agent TEXT NOT NULL,
    turn INTEGER NOT NULL,
    type TEXT NOT NULL,
    data TEXT NOT NULL,
    created INTEGER NOT NULL
);
CREATE INDEX entries_by_agent ON entries (agent, seq);
CREATE INDEX entries_by_type ON entries (agent, type, seq);
CREATE TABLE snapshots (hash TEXT PRIMARY KEY, data TEXT NOT NULL);
"""
UPGRADES: tuple[str, ...] = ()  # one script for each format after the first

_PARSERS: dict[str, TypeAdapter] = {
    "user": TypeAdapter(UserData),
    "assistant": TypeAdapter(AssistantData),
    "tool_result": TypeAdapter(ToolResultData),
    "harness": TypeAdapter(HarnessData),
    "compact_start": TypeAdapter(CompactStartData),
    "compact_end": TypeAdapter(CompactEndData),
    "snapshot": TypeAdapter(SnapshotData),
    "event": TypeAdapter(EventData),
}


@dataclass(frozen=True)
class Entry:
    seq: int
    agent: str
    turn: int
    type: str
    data: Any  # the model of `type`, or None when the row cannot be read
    created: int


@dataclass(frozen=True)
class Context:
    summary: str | None
    entries: list[Entry]
    compacted: int = 0  # the seq of the summary's `compact_end`, 0 with no summary
    changed: int = 0  # the seq from which another system prompt or tools are sent, 0 if never changed


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def open_chat(folder: Path) -> sqlite3.Connection:
    folder.mkdir(parents=True, exist_ok=True)
    return database.open_database(folder / "chat.db", SCHEMA, UPGRADES)


# ---- agents ----------------------------------------------------------------------------------------------


def add_agent(
    db: sqlite3.Connection,
    name: str,
    template: str,
    parent: str | None = None,
    *,
    persistent: bool = True,
    forked_from: str | None = None,
    forked_seq: int | None = None,
) -> Agent:
    """A new instance. Names are unique in the chat, released ones included."""
    made = Agent(
        name=name,
        template=template,
        parent=parent,
        persistent=persistent,
        forked_from=forked_from,
        forked_seq=forked_seq,
        created=now_ms(),
    )
    db.execute(
        "INSERT INTO agents (name, template, parent, persistent, forked_from, forked_seq, created)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (name, template, parent, persistent, forked_from, forked_seq, made.created),
    )
    return made


def agent(db: sqlite3.Connection, name: str) -> Agent | None:
    row = db.execute("SELECT * FROM agents WHERE name = ?", (name,)).fetchone()
    return Agent.model_validate(dict(row)) if row else None


def agents(db: sqlite3.Connection) -> list[Agent]:
    rows = db.execute("SELECT * FROM agents ORDER BY created, rowid").fetchall()
    return [Agent.model_validate(dict(row)) for row in rows]


def step_end(db: sqlite3.Connection, name: str) -> int:
    """The last entry of the agent's last completed step, a reply with all its tool results, or
    0 before its first: a fork gets the history up to there."""
    end, waiting = 0, set[str]()
    for found in reversed(list(latest(db, name, ("assistant", "tool_result")))):
        data = found.data
        if isinstance(data, AssistantData) and data.stop not in ("error", "refusal"):
            calls = [b for b in data.content if b.type == "tool_call"]
            # an interrupted reply's half-made calls never ran
            waiting = (
                set() if data.stop == "interrupted" else {b.call_id for b in calls}
            )
        elif isinstance(data, ToolResultData) and data.call_id in waiting:
            waiting.discard(data.call_id)
        else:
            continue
        if not waiting:
            end = found.seq
    return end


def release(db: sqlite3.Connection, name: str) -> None:
    db.execute(
        "UPDATE agents SET released = ? WHERE name = ? AND released IS NULL",
        (now_ms(), name),
    )


# ---- entries ---------------------------------------------------------------------------------------------


def append(db: sqlite3.Connection, agent: str, turn: int, data: EntryData) -> Entry:
    """Add one entry to the end of the chat, as it happens."""
    kind, created = ENTRY_TYPES[type(data)], now_ms()
    seq = db.execute(
        "INSERT INTO entries (agent, turn, type, data, created) VALUES (?, ?, ?, ?, ?)",
        (agent, turn, kind, _json(data), created),
    ).lastrowid
    assert seq is not None
    return Entry(seq, agent, turn, kind, data, created)


def page(
    db: sqlite3.Connection, agent: str, before: int | None = None, limit: int = 50
) -> list[Entry]:
    """The newest entries of an agent's history before `before`, oldest first."""
    where, args = _history(db, agent)
    if before is not None:
        where, args = f"{where} AND seq < ?", [*args, before]
    rows = db.execute(
        f"SELECT * FROM entries WHERE {where} ORDER BY seq DESC LIMIT ?",
        [*args, limit],
    ).fetchall()
    return [_entry(row) for row in reversed(rows)]


def entry(db: sqlite3.Connection, seq: int) -> Entry | None:
    row = db.execute("SELECT * FROM entries WHERE seq = ?", (seq,)).fetchone()
    return _entry(row) if row else None


def turn(db: sqlite3.Connection, agent: str, number: int, type: str) -> list[Entry]:
    """The agent's entries of one type in one turn, in order."""
    where, args = _history(db, agent)
    rows = db.execute(
        f"SELECT * FROM entries WHERE {where} AND turn = ? AND type = ? ORDER BY seq",
        [*args, number, type],
    ).fetchall()
    return [_entry(row) for row in rows]


def last_turn(db: sqlite3.Connection, agent: str) -> int:
    """The number of the agent's latest turn, 0 before its first (a fork goes on from its
    source's)."""
    where, args = _history(db, agent)
    row = db.execute(f"SELECT max(turn) FROM entries WHERE {where}", args).fetchone()
    return row[0] or 0


def latest(db: sqlite3.Connection, agent: str, types: Sequence[str]) -> Iterator[Entry]:
    """The agent's entries of these types, the newest first, without the exchanges of its
    compactions: what was asked of the summarizer and its replies are not something the agent said
    or was told."""
    inside = _compactions(db, agent)
    where, args = _history(db, agent)
    marks = ", ".join("?" for _ in types)
    rows = db.execute(
        f"SELECT * FROM entries WHERE {where} AND type IN ({marks}) ORDER BY seq DESC",
        [*args, *types],
    )
    return (_entry(row) for row in rows if not _summarizing(row, inside))


def _compactions(
    db: sqlite3.Connection, agent: str
) -> list[tuple[str, int, int | None]]:
    """Each compaction in the history: who wrote it, its first entry and its last (None while it
    goes on)."""
    where, args = _history(db, agent)
    rows = db.execute(
        f"SELECT seq, agent, type FROM entries WHERE {where}"
        " AND type IN ('compact_start', 'compact_end') ORDER BY seq",
        args,
    )
    found: list[tuple[str, int, int | None]] = []
    started: dict[str, int] = {}
    for row in rows:
        if row["type"] == "compact_start":
            started[row["agent"]] = row["seq"]
        elif row["agent"] in started:
            found.append((row["agent"], started.pop(row["agent"]), row["seq"]))
    return [*found, *((name, seq, None) for name, seq in started.items())]


def _summarizing(
    row: sqlite3.Row, compactions: list[tuple[str, int, int | None]]
) -> bool:
    """Whether the row is part of a compaction's exchange with the model. A note that fell inside
    one (written while it waited to begin) is not, and is sent."""
    return row["type"] in ("user", "assistant") and any(
        row["agent"] == name
        and first <= row["seq"]
        and (last is None or row["seq"] <= last)
        for name, first, last in compactions
    )


def own(db: sqlite3.Connection, agent: str, types: Sequence[str]) -> list[Entry]:
    """The entries of these types the agent wrote itself (not what a fork got from its source),
    oldest first."""
    marks = ", ".join("?" for _ in types)
    rows = db.execute(
        f"SELECT * FROM entries WHERE agent = ? AND type IN ({marks}) ORDER BY seq",
        [agent, *types],
    ).fetchall()
    return [_entry(row) for row in rows]


def last_seq(db: sqlite3.Connection) -> int:
    return db.execute("SELECT max(seq) FROM entries").fetchone()[0] or 0


def context(db: sqlite3.Connection, agent: str) -> Context:
    """What a request for `agent` is built from: the latest summary, if it was compacted, and the
    entries from its `keepFrom` on, without the compactions themselves (what lies between a
    `compact_start` and its `compact_end`) and without what is only for the screen."""
    summary, keep_from, compacted = None, 0, 0
    where, args = _history(db, agent)
    ends = db.execute(
        f"SELECT * FROM entries WHERE {where} AND type = 'compact_end' ORDER BY seq DESC",
        args,
    )
    for row in ends:
        end = _entry(row).data
        if end is not None and end.text is not None:
            # with no keepFrom, nothing was kept: only what came after the compaction
            summary, compacted = end.text, row["seq"]
            keep_from = row["seq"] if end.keep_from is None else end.keep_from
            break
    rows = db.execute(
        f"SELECT * FROM entries WHERE {where} AND seq >= ? ORDER BY seq",
        [*args, keep_from],
    ).fetchall()

    # a compaction's exchange is sent only while it goes on: it is the summary request
    closed = [c for c in _compactions(db, agent) if c[2] is not None]
    unsent = {"event", "snapshot", "compact_start", "compact_end"}
    entries = [
        _entry(row)
        for row in rows
        if row["type"] not in unsent and not _summarizing(row, closed)
    ]
    # an agent's first snapshot is what it started with; each one after it changed something
    snapshots = db.execute(
        f"SELECT seq FROM entries WHERE {where} AND type = 'snapshot' ORDER BY seq",
        args,
    ).fetchall()
    changed = snapshots[-1]["seq"] if len(snapshots) > 1 else 0
    return Context(summary, entries, compacted, changed)


def _lineage(db: sqlite3.Connection, name: str) -> list[tuple[str, int | None]]:
    """The agent, and for a fork its sources, each with the last entry of it that counts."""
    parts: list[tuple[str, int | None]] = [(name, None)]
    upto: int | None = None
    current = agent(db, name)
    while current and current.forked_from and current.forked_seq is not None:
        upto = current.forked_seq if upto is None else min(upto, current.forked_seq)
        parts.append((current.forked_from, upto))
        current = agent(db, current.forked_from)
    return parts


def _history(db: sqlite3.Connection, name: str) -> tuple[str, list[Any]]:
    """The SQL condition for the entries of an agent's history, and its values."""
    terms, args = [], []
    for part, upto in _lineage(db, name):
        if upto is None:
            terms.append("agent = ?")
            args.append(part)
        else:
            terms.append("(agent = ? AND seq <= ?)")
            args += [part, upto]
    return f"({' OR '.join(terms)})", args


def _entry(row: sqlite3.Row) -> Entry:
    try:
        data = _PARSERS[row["type"]].validate_json(row["data"])
    except (KeyError, ValueError) as exc:  # one bad row must not lose the chat
        log.warning("Entry %s of a chat cannot be read: %s", row["seq"], exc)
        data = None
    return Entry(
        row["seq"], row["agent"], row["turn"], row["type"], data, row["created"]
    )


# ---- system prompts and tools ----------------------------------------------------------------------------


def add_prompt(db: sqlite3.Connection, prompt: Prompt) -> str:
    """Keep a system prompt and tools once, however many agents are sent them; returns the hash
    a `snapshot` entry points with."""
    data = _json(prompt)
    digest = hashlib.sha256(data.encode()).hexdigest()
    db.execute(
        "INSERT OR IGNORE INTO snapshots (hash, data) VALUES (?, ?)", (digest, data)
    )
    return digest


def prompt(db: sqlite3.Connection, digest: str) -> Prompt | None:
    row = db.execute("SELECT data FROM snapshots WHERE hash = ?", (digest,)).fetchone()
    try:
        return Prompt.model_validate_json(row["data"]) if row else None
    except ValueError:
        log.warning("The snapshot %s cannot be read", digest)
        return None


def prompt_in_use(db: sqlite3.Connection, agent: str) -> Prompt:
    """The system prompt and tools `agent` was last sent: of each, the latest that is not None."""
    where, args = _history(db, agent)
    found = Prompt()
    for row in db.execute(
        f"SELECT * FROM entries WHERE {where} AND type = 'snapshot' ORDER BY seq DESC",
        args,
    ).fetchall():
        entry = _entry(row).data
        kept = prompt(db, entry.hash) if entry else None
        if kept:
            found.system = found.system if found.system is not None else kept.system
            if found.tools is None:
                found.tools, found.servers = kept.tools, kept.servers
        if found.system is not None and found.tools is not None:
            break
    return found


# ---- blobs -----------------------------------------------------------------------------------------------


def add_blob(folder: Path, data: bytes) -> str:
    """Keep an image or PDF under the sha256 of its bytes, which is returned."""
    digest = hashlib.sha256(data).hexdigest()
    path = folder / "blobs" / digest
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        part = path.with_name(f"{digest}.part")
        part.write_bytes(data)
        part.replace(path)
    return digest


def read_blob(folder: Path, digest: str) -> bytes | None:
    try:
        return (folder / "blobs" / digest).read_bytes()
    except FileNotFoundError:
        return None


# ---- JSON ------------------------------------------------------------------------------------------------


def _json(model: BaseModel) -> str:
    return json.dumps(
        _clean(model.model_dump(by_alias=True)),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _clean(value: Any) -> Any:
    """Replace what no request can carry (a lone surrogate, as a broken tool output may give),
    or every later request with this entry would be rejected."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value
