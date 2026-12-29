"""index.db: one row per chat, what the universe lists, so listing never opens the chats
themselves. It is backed up after every change."""

import sqlite3
from pathlib import Path

from protean import config
from protean.chat import database
from protean.chat.schemas import Chat

SCHEMA = """
CREATE TABLE chats (
    id TEXT PRIMARY KEY,
    family TEXT NOT NULL,
    title TEXT NOT NULL,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    parent_chat TEXT,
    parent_seq INTEGER
);
CREATE INDEX chats_by_family ON chats (family, updated);
"""
UPGRADES: tuple[str, ...] = ()


def path() -> Path:
    return config.CHATS_DIR / "index.db"


def open_index() -> sqlite3.Connection:
    config.CHATS_DIR.mkdir(parents=True, exist_ok=True)
    return database.open_database(path(), SCHEMA, UPGRADES)


def add(db: sqlite3.Connection, chat: Chat) -> None:
    db.execute(
        "INSERT INTO chats (id, family, title, created, updated, parent_chat, parent_seq)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            chat.id,
            chat.family,
            chat.title,
            chat.created,
            chat.updated,
            chat.parent_chat,
            chat.parent_seq,
        ),
    )
    database.backup(db, path())


def get(db: sqlite3.Connection, chat_id: str) -> Chat | None:
    row = db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    return Chat.model_validate(dict(row)) if row else None


def page(
    db: sqlite3.Connection, family: str, before: int | None = None, limit: int = 50
) -> list[Chat]:
    """A family's chats, the latest used first; `before` is the `updated` of the last one shown."""
    where, args = "family = ?", [family]
    if before is not None:
        where, args = f"{where} AND updated < ?", [*args, before]
    rows = db.execute(
        f"SELECT * FROM chats WHERE {where} ORDER BY updated DESC LIMIT ?",
        [*args, limit],
    ).fetchall()
    return [Chat.model_validate(dict(row)) for row in rows]


def update(
    db: sqlite3.Connection,
    chat_id: str,
    *,
    title: str | None = None,
    updated: int | None = None,
) -> None:
    db.execute(
        "UPDATE chats SET title = coalesce(?, title), updated = coalesce(?, updated) WHERE id = ?",
        (title, updated, chat_id),
    )
    database.backup(db, path())


def remove(db: sqlite3.Connection, chat_id: str) -> None:
    db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
    database.backup(db, path())
