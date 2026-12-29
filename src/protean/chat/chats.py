"""Whole chats: their folders under chats/<family>/<chat-id>/, and their rows in index.db."""

import contextlib
import os
import shutil
import sqlite3
import uuid
from collections.abc import Callable
from pathlib import Path

from protean import config
from protean.chat import database, index, store
from protean.chat.schemas import Chat, CompactEndData
from protean.core.errors import NOT_FOUND, AppError


def folder(family: str, chat_id: str) -> Path:
    return config.CHATS_DIR / family / chat_id


def create(
    index_db: sqlite3.Connection, family: str, root_template: str, title: str
) -> Chat:
    """A new chat of `family`, with its root instance."""
    now = store.now_ms()
    chat = Chat(
        id=uuid.uuid4().hex, family=family, title=title, created=now, updated=now
    )
    with contextlib.closing(store.open_chat(folder(family, chat.id))) as db:
        store.add_agent(db, "root", root_template)
    index.add(index_db, chat)
    return chat


def delete(index_db: sqlite3.Connection, chat: Chat) -> None:
    """Remove a chat. Its branches are whole chats of their own and stay."""
    index.remove(index_db, chat.id)
    shutil.rmtree(folder(chat.family, chat.id), ignore_errors=True)


def branch(index_db: sqlite3.Connection, source: Chat, turn: int) -> Chat:
    """A new chat that goes on from the end of the root's turn `turn`: a copy of chat.db (a
    reflink where the filesystem can, so it takes no space until one of them is written), cut
    there. Images and PDFs are hard links, as they never change; job logs are copied, as one may
    still be growing."""
    origin = folder(source.family, source.id)
    with contextlib.closing(store.open_chat(origin)) as db:
        point = db.execute(
            "SELECT seq, created FROM entries WHERE agent = 'root' AND turn = ?"
            " ORDER BY seq DESC LIMIT 1",
            (turn,),
        ).fetchone()
        if point is None:
            raise AppError(
                404, NOT_FOUND, f"This chat has no turn {turn} to branch from."
            )

        now = store.now_ms()
        chat = Chat(
            id=uuid.uuid4().hex,
            family=source.family,
            title=source.title,
            created=now,
            updated=point["created"],
            parent_chat=source.id,
            parent_seq=point["seq"],
        )
        target = folder(chat.family, chat.id)
        try:
            target.mkdir(parents=True)
            _copy_database(db, origin / "chat.db", target / "chat.db")
            _copy_folder(origin / "blobs", target / "blobs", os.link)
            _copy_folder(origin / "jobs", target / "jobs", shutil.copyfile)
            with contextlib.closing(store.open_chat(target)) as copy:
                _cut(copy, point["seq"], point["created"])
                database.backup(copy, target / "chat.db")
            index.add(index_db, chat)
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
    return chat


def _copy_database(db: sqlite3.Connection, source: Path, target: Path) -> None:
    """Copy the file once everything is in it. While another connection holds it, a page by page
    copy is made instead, which shares no space."""
    busy = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    if busy:
        with contextlib.closing(sqlite3.connect(target)) as copy:
            db.backup(copy)
    else:
        shutil.copyfile(source, target)


def _copy_folder(
    source: Path, target: Path, copy: Callable[[Path, Path], object]
) -> None:
    if not source.is_dir():
        return
    target.mkdir()
    for file in source.iterdir():
        if file.is_file() and file.suffix != ".part":
            copy(file, target / file.name)


def _cut(db: sqlite3.Connection, seq: int, when: int) -> None:
    """End a copied chat at entry `seq`, written at `when`: later entries and agents go, and later
    releases are undone. A compaction cut in two is closed with no summary."""
    with database.transaction(db):
        db.execute("DELETE FROM entries WHERE seq > ?", (seq,))
        db.execute(
            "DELETE FROM agents WHERE name != 'root' AND name NOT IN (SELECT agent FROM entries)"
        )
        db.execute("UPDATE agents SET released = NULL WHERE released > ?", (when,))
        open_compactions = db.execute(
            "SELECT agent, turn FROM entries AS s WHERE type = 'compact_start' AND NOT EXISTS"
            " (SELECT 1 FROM entries AS e WHERE e.agent = s.agent AND e.type = 'compact_end'"
            " AND e.seq > s.seq)"
        ).fetchall()
        for row in open_compactions:
            store.append(db, row["agent"], row["turn"], CompactEndData())
