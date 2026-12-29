from pathlib import Path

import pytest

from protean.chat import database
from protean.core.errors import CORRUPT_FILE, NEWER_PROTEAN, AppError

SCHEMA = "CREATE TABLE notes (text TEXT);"


def notes(db) -> list[str]:
    return [row["text"] for row in db.execute("SELECT text FROM notes")]


def test_a_new_file_is_made_in_the_current_format(tmp_path: Path) -> None:
    db = database.open_database(tmp_path / "a.db", SCHEMA, ())
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1


def test_an_older_file_is_upgraded_and_a_copy_of_it_kept(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    db = database.open_database(path, SCHEMA, ())
    db.execute("INSERT INTO notes VALUES ('old')")
    db.close()

    newer = ("ALTER TABLE notes ADD COLUMN color TEXT;",)
    db = database.open_database(path, SCHEMA, newer)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    assert [r["color"] for r in db.execute("SELECT color FROM notes")] == [None]
    old = database.open_database(tmp_path / "a.db.v1.bak", SCHEMA, ())
    assert notes(old) == ["old"]


def test_a_failed_upgrade_leaves_the_file_as_it_was(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    database.open_database(path, SCHEMA, ()).close()
    with pytest.raises(Exception, match="no such table"):
        database.open_database(
            path, SCHEMA, ("ALTER TABLE notes ADD COLUMN a; DROP TABLE missing;",)
        )
    db = database.open_database(path, SCHEMA, ())
    assert [c[1] for c in db.execute("PRAGMA table_info(notes)")] == ["text"]


def test_a_file_from_a_newer_protean_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    database.open_database(path, SCHEMA, ("SELECT 1;",)).close()
    with pytest.raises(AppError) as refused:
        database.open_database(path, SCHEMA, ())
    assert refused.value.code == NEWER_PROTEAN


def test_a_damaged_file_gives_way_to_its_backup(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    db = database.open_database(path, SCHEMA, ())
    db.execute("INSERT INTO notes VALUES ('saved')")
    database.backup(db, path)
    db.execute("INSERT INTO notes VALUES ('after the backup')")
    db.close()
    path.write_bytes(b"not a database at all" * 100)

    db = database.open_database(path, SCHEMA, ())
    assert notes(db) == ["saved"]
    [aside] = [p for p in tmp_path.iterdir() if ".damaged-" in p.name]
    assert aside.read_bytes().startswith(b"not a database")


def test_a_damaged_file_with_no_backup_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    path.write_bytes(b"not a database at all" * 100)
    with pytest.raises(AppError) as broken:
        database.open_database(path, SCHEMA, ())
    assert broken.value.code == CORRUPT_FILE
    assert path.exists()  # nothing is thrown away


def test_a_missing_file_comes_back_from_its_backup(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    db = database.open_database(path, SCHEMA, ())
    database.backup(db, path)
    db.close()
    path.unlink()
    assert notes(database.open_database(path, SCHEMA, ())) == []


def test_a_bad_copy_never_replaces_a_good_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.db"
    db = database.open_database(path, SCHEMA, ())
    database.backup(db, path)
    good = (tmp_path / "a.db.bak").read_bytes()
    db.execute("INSERT INTO notes VALUES ('new')")

    monkeypatch.setattr(database, "_sound", lambda _: False)
    database.backup(db, path)
    assert (tmp_path / "a.db.bak").read_bytes() == good
    assert not (tmp_path / "a.db.bak.new").exists()
