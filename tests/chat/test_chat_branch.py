import os
import sqlite3

import pytest

from protean.chat import chats, index, store
from protean.chat.schemas import Chat, CompactStartData, TextBlock, UserData
from protean.core.errors import NOT_FOUND, AppError


def said(text: str) -> UserData:
    return UserData(content=[TextBlock(text=text)])


def texts(db: sqlite3.Connection, agent: str) -> list[str]:
    return [e.data.content[0].text for e in store.page(db, agent) if e.type == "user"]


def open_chat(chat: Chat) -> sqlite3.Connection:
    return store.open_chat(chats.folder(chat.family, chat.id))


@pytest.fixture
def index_db(home) -> sqlite3.Connection:
    return index.open_index()


def two_turns(index_db) -> tuple[Chat, sqlite3.Connection, str]:
    """A chat whose second turn made a sub-agent, released one of the first turn, and left a
    compaction open. Returns the chat, its database and the hash of an image in it."""
    chat = chats.create(index_db, "me_crew", "lead", "compare them")
    folder = chats.folder(chat.family, chat.id)
    db = open_chat(chat)
    digest = store.add_blob(folder, b"image")
    (folder / "jobs").mkdir()
    (folder / "jobs" / "job-1.log").write_text("output\n")

    store.append(db, "root", 1, said("first"))
    store.add_agent(db, "scout", "researcher", "root")
    store.append(db, "scout", 1, said("look"))
    store.append(db, "scout", 1, CompactStartData(reason="manual"))
    store.append(db, "root", 1, said("done with turn one"))

    store.append(db, "root", 2, said("second"))
    store.add_agent(db, "writer", "writer", "root")
    store.append(db, "writer", 1, said("write"))
    db.execute("UPDATE agents SET released = created + 60000 WHERE name = 'scout'")
    return chat, db, digest


def test_a_branch_ends_at_the_chosen_turn_and_leaves_the_original(index_db) -> None:
    source, db, digest = two_turns(index_db)
    made = chats.branch(index_db, source, turn=1)

    assert (made.parent_chat, made.family, made.title) == (
        source.id,
        "me_crew",
        "compare them",
    )
    copy = open_chat(made)
    assert texts(copy, "root") == ["first", "done with turn one"]
    assert [a.name for a in store.agents(copy)] == ["root", "scout"]  # no writer
    scout = store.agent(copy, "scout")
    assert scout is not None and scout.released is None  # released later
    assert store.page(copy, "scout")[-1].type == "compact_end"  # closed, no summary
    assert made.parent_seq == store.page(copy, "root")[-1].seq
    assert index.get(index_db, made.id) == made

    assert texts(db, "root") == ["first", "done with turn one", "second"]
    assert [a.name for a in store.agents(db)] == ["root", "scout", "writer"]

    origin, target = (chats.folder("me_crew", c.id) for c in (source, made))
    assert (
        os.stat(target / "blobs" / digest).st_ino
        == os.stat(origin / "blobs" / digest).st_ino
    )
    log = target / "jobs" / "job-1.log"
    assert log.read_text() == "output\n"
    assert os.stat(log).st_ino != os.stat(origin / "jobs" / "job-1.log").st_ino


def test_deleting_the_parent_leaves_the_branch_whole(index_db) -> None:
    source, db, digest = two_turns(index_db)
    made = chats.branch(index_db, source, turn=2)
    db.close()
    chats.delete(index_db, source)

    assert not chats.folder("me_crew", source.id).exists()
    assert index.get(index_db, source.id) is None
    assert texts(open_chat(made), "root")[-1] == "second"
    assert store.read_blob(chats.folder("me_crew", made.id), digest) == b"image"


def test_a_branch_needs_a_turn_that_exists(index_db) -> None:
    source, _, _ = two_turns(index_db)
    with pytest.raises(AppError) as missing:
        chats.branch(index_db, source, turn=7)
    assert missing.value.code == NOT_FOUND
    assert len(index.page(index_db, "me_crew")) == 1
