from protean import config
from protean.chat import index
from protean.chat.schemas import Chat


def chat(n: int, family: str = "me_crew") -> Chat:
    return Chat(id=f"c{n}", family=family, title=f"chat {n}", created=n, updated=n)


def test_chats_are_listed_newest_first_a_page_at_a_time(home) -> None:
    db = index.open_index()
    for made in (chat(1), chat(2), chat(3), chat(9, "me_other")):
        index.add(db, made)

    assert [c.id for c in index.page(db, "me_crew", limit=2)] == ["c3", "c2"]
    assert [c.id for c in index.page(db, "me_crew", before=2)] == ["c1"]

    index.update(db, "c1", updated=10)
    index.update(db, "c2", title="renamed")
    assert [c.id for c in index.page(db, "me_crew")] == ["c1", "c3", "c2"]
    renamed = index.get(db, "c2")
    assert renamed is not None and renamed.title == "renamed"

    index.remove(db, "c2")
    assert index.get(db, "c2") is None
    assert (config.CHATS_DIR / "index.db.bak").exists()  # after every change
