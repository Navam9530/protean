"""A SQLite file of chats (index.db, or a chat's chat.db): checked when opened, brought to the
current format, and backed up. A damaged file is put aside and its backup takes its place.

`PRAGMA user_version` numbers the format: each file is upgraded the first time it is opened by a
Protean that has a newer one, after a copy of it is kept (`<name>.v<old>.bak`).
"""

import contextlib
import logging
import shutil
import sqlite3
import time
from collections.abc import Generator, Sequence
from pathlib import Path

from protean.core.errors import CORRUPT_FILE, NEWER_PROTEAN, AppError

log = logging.getLogger(__name__)


def open_database(
    path: Path, schema: str, upgrades: Sequence[str]
) -> sqlite3.Connection:
    """Open `path` in the format `len(upgrades) + 1`, making it with `schema` when it is new.
    `upgrades[n]` takes format n + 1 to n + 2."""
    damaged = path.exists() and not _sound(path)
    lost = not path.exists() and _backup_of(path).exists()
    if damaged or lost:
        _restore(path)
    db = _connect(path)
    try:
        current = len(upgrades) + 1
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > current:
            raise AppError(
                409,
                NEWER_PROTEAN,
                f"{path.name} was written by a newer Protean: update Protean to open it.",
            )
        if version == 0:
            _migrate(db, [schema], current)
        elif version < current:
            _copy(db, path.with_name(f"{path.name}.v{version}.bak"))
            _migrate(db, upgrades[version - 1 :], current)
    except BaseException:
        db.close()
        raise
    return db


@contextlib.contextmanager
def transaction(db: sqlite3.Connection) -> Generator[None]:
    """Everything written inside lands together, or not at all."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def backup(db: sqlite3.Connection, path: Path) -> None:
    """Copy the open database of `path` to `<name>.bak`. The copy replaces the last one only when
    it is sound, so a damaged database never overwrites a good backup."""
    fresh = path.with_name(f"{path.name}.bak.new")
    fresh.unlink(missing_ok=True)
    try:
        _copy(db, fresh)
        if not _sound(fresh):
            raise sqlite3.DatabaseError("the copy did not pass its check")
        fresh.replace(_backup_of(path))
    except sqlite3.DatabaseError:  # the last backup stays; a turn must not fail on this
        log.exception("Could not back up %s", path)
        fresh.unlink(missing_ok=True)


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None)  # transactions are explicit
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode = WAL")
    return db


def _backup_of(path: Path) -> Path:
    return path.with_name(f"{path.name}.bak")


def _copy(db: sqlite3.Connection, target: Path) -> None:
    with contextlib.closing(sqlite3.connect(target)) as copy:
        db.backup(copy)


def _sound(path: Path) -> bool:
    try:
        with contextlib.closing(sqlite3.connect(path)) as db:
            return db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    except sqlite3.OperationalError:
        raise  # locked, unreadable disk: not damage, and nothing to overwrite
    except sqlite3.DatabaseError:
        return False


def _restore(path: Path) -> None:
    saved = _backup_of(path)
    if not saved.exists() or not _sound(saved):
        raise AppError(
            500, CORRUPT_FILE, f"{path} is damaged and has no sound backup to restore."
        )
    aside = path.with_name(f"{path.name}.damaged-{time.time_ns() // 1_000_000}")
    for suffix in ("", "-wal", "-shm"):  # a damaged file's journal must not follow
        part = path.with_name(path.name + suffix)
        if part.exists():
            part.rename(aside.with_name(aside.name + suffix))
    shutil.copyfile(saved, path)
    log.warning(
        "%s was damaged: its backup is restored; the damaged file is %s", path, aside
    )


def _migrate(db: sqlite3.Connection, scripts: Sequence[str], version: int) -> None:
    body = "\n".join(scripts)
    try:
        db.executescript(f"BEGIN;\n{body}\nPRAGMA user_version = {version};\nCOMMIT;")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
