import json
import sqlite3
from pathlib import Path

import pytest

from protean.chat import store
from protean.chat.schemas import (
    AssistantData,
    CompactEndData,
    CompactStartData,
    HookStartData,
    ModelRef,
    Native,
    Prompt,
    SnapshotData,
    TextBlock,
    Timing,
    ToolCallBlock,
    ToolDef,
    UserData,
)


def said(text: str) -> UserData:
    return UserData(content=[TextBlock(text=text)])


def replied(text: str, *calls: ToolCallBlock) -> AssistantData:
    model = ModelRef(
        connection="c", provider="anthropic", api="anthropic-messages", name="m"
    )
    return AssistantData(
        content=[TextBlock(text=text), *calls],
        stop="tool_use" if calls else "end_turn",
        model=model,
        timing=Timing(started=1),
    )


def texts(entries: list[store.Entry]) -> list[str]:
    return [e.data.content[0].text for e in entries]


@pytest.fixture
def db(tmp_path: Path) -> sqlite3.Connection:
    chat = store.open_chat(tmp_path / "chat")
    store.add_agent(chat, "root", "lead")
    return chat


def test_entries_come_back_as_written_a_page_at_a_time(db) -> None:
    native = Native(
        provider="anthropic",
        api="anthropic-messages",
        connection="c",
        model="m",
        data={"signature": "s", "extra": None},  # sent back exactly as it came
    )
    call = ToolCallBlock(call_id="t1", name="bash", args={"limit": None}, native=native)
    store.append(db, "root", 1, said("one"))
    store.append(db, "root", 1, replied("two", call))
    store.append(db, "root", 2, said("three"))

    newest = store.page(db, "root", limit=2)
    assert texts(newest) == ["two", "three"]
    assert newest[0].data.content[1] == call
    older = store.page(db, "root", before=newest[0].seq)
    assert [(e.type, e.turn) for e in older] == [("user", 1)]
    raw = db.execute("SELECT data FROM entries WHERE seq = 2").fetchone()["data"]
    assert (
        json.loads(raw)["content"][1]["callId"] == "t1"
    )  # camelCase, as the format says


def test_a_fork_reads_its_source_only_up_to_where_it_was_forked(db) -> None:
    store.add_agent(db, "scout", "researcher", "root")
    store.append(db, "scout", 1, said("find it"))
    seen = store.append(db, "scout", 1, replied("found"))
    store.append(db, "scout", 2, said("after the fork"))
    store.add_agent(
        db, "scout-2", "researcher", "root", forked_from="scout", forked_seq=seen.seq
    )
    store.append(db, "scout-2", 2, said("go on"))
    store.add_agent(  # a fork of a fork keeps both limits
        db, "scout-3", "researcher", "root", forked_from="scout-2", forked_seq=10**9
    )

    for name in ("scout-2", "scout-3"):
        assert texts(store.page(db, name)) == ["find it", "found", "go on"]
    assert texts(store.page(db, "scout"))[-1] == "after the fork"


def test_a_request_reads_from_the_last_summary_and_skips_compactions(db) -> None:
    store.append(db, "root", 1, said("old"))
    kept = store.append(db, "root", 2, said("kept"))
    store.append(db, "root", 2, replied("answer"))
    store.append(db, "root", 3, CompactStartData(reason="threshold"))
    store.append(db, "root", 3, said("summarize"))
    store.append(db, "root", 3, replied("the summary"))
    end = store.append(
        db, "root", 3, CompactEndData(text="the summary", keep_from=kept.seq)
    )
    store.append(db, "root", 3, SnapshotData(hash="h"))
    store.append(db, "root", 3, HookStartData(run="h-1", event="turnStart", hook="log"))
    store.append(db, "root", 3, said("new"))

    context = store.context(db, "root")
    assert context.summary == "the summary" and context.compacted == end.seq
    assert texts(context.entries) == ["kept", "answer", "new"]


def test_a_later_snapshot_says_from_where_the_prompt_or_tools_changed(db) -> None:
    store.append(db, "root", 1, SnapshotData(hash="first"))
    store.append(db, "root", 1, said("one"))
    assert store.context(db, "root").changed == 0  # what it started with is no change
    store.append(db, "root", 1, replied("answer"))
    store.add_agent(db, "other", "lead", "root", forked_from="root", forked_seq=3)
    assert store.context(db, "other").changed == 0
    later = store.append(db, "other", 2, SnapshotData(hash="second"))
    assert store.context(db, "other").changed == later.seq
    assert store.context(db, "root").changed == 0


def test_a_compaction_that_kept_nothing_sends_only_what_came_after(db) -> None:
    store.append(db, "root", 1, said("old"))
    store.append(db, "root", 2, CompactStartData(reason="overflow"))
    store.append(db, "root", 2, CompactEndData(text="all of it", keep_from=None))
    store.append(db, "root", 2, said("new"))

    context = store.context(db, "root")
    assert context.summary == "all of it" and texts(context.entries) == ["new"]


def test_a_stopped_compaction_changes_nothing(db) -> None:
    store.append(db, "root", 1, said("first"))
    store.append(db, "root", 2, CompactStartData(reason="manual"))
    store.append(db, "root", 2, said("summarize"))
    store.append(db, "root", 2, CompactEndData())
    store.append(db, "root", 2, said("second"))

    context = store.context(db, "root")
    assert context.summary is None and context.compacted == 0
    assert texts(context.entries) == ["first", "second"]


def test_a_prompt_and_tools_are_kept_once_and_the_latest_of_each_is_in_use(db) -> None:
    tools = [ToolDef(name="bash", input_schema={"type": "object"})]
    first = store.add_prompt(db, Prompt(system="be brief", tools=tools))
    assert store.add_prompt(db, Prompt(system="be brief", tools=tools)) == first
    changed = store.add_prompt(db, Prompt(system="be thorough"))  # only the prompt
    store.append(db, "root", 1, SnapshotData(hash=first))
    store.append(db, "root", 2, SnapshotData(hash=changed))

    used = store.prompt_in_use(db, "root")
    assert used.system == "be thorough" and used.tools == tools
    assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 2


def test_images_are_kept_once_by_their_content(tmp_path: Path) -> None:
    folder = tmp_path / "chat"
    store.open_chat(folder)
    digest = store.add_blob(folder, b"\x89PNG data")
    assert store.add_blob(folder, b"\x89PNG data") == digest
    assert [p.name for p in (folder / "blobs").iterdir()] == [digest]
    assert store.read_blob(folder, digest) == b"\x89PNG data"
    assert store.read_blob(folder, "0" * 64) is None


def test_characters_no_request_can_carry_are_replaced(db) -> None:
    store.append(db, "root", 1, said("broken \ud800 output"))
    assert texts(store.page(db, "root")) == ["broken ? output"]


def test_a_row_that_cannot_be_read_does_not_lose_the_chat(db) -> None:
    store.append(db, "root", 1, said("fine"))
    bad = store.append(db, "root", 2, said("soon broken"))
    db.execute("UPDATE entries SET data = '{' WHERE seq = ?", (bad.seq,))

    first, second = store.page(db, "root")
    assert first.data is not None and second.data is None


def test_a_name_is_used_once_in_a_chat(db) -> None:
    store.add_agent(db, "scout", "researcher", "root")
    store.release(db, "scout")
    with pytest.raises(sqlite3.IntegrityError):
        store.add_agent(db, "scout", "researcher", "root")
    scout = store.agent(db, "scout")
    assert scout is not None and scout.released is not None
