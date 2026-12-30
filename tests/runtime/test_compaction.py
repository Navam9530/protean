"""What a compaction keeps: the last two turns, or what of them fits, cut between steps."""

from protean.chat.schemas import (
    AssistantData,
    HarnessData,
    ModelRef,
    TextBlock,
    Timing,
    ToolCallBlock,
    ToolResultData,
    UserData,
)
from protean.chat.store import Entry
from protean.runtime.compaction import _pieces, keep_point

MODEL = ModelRef(connection="c", provider="anthropic", api="x", name="m")


def said(text: str) -> UserData:
    return UserData(content=[TextBlock(text=text)])


def reply(text: str, *calls: str) -> AssistantData:
    content = [
        TextBlock(text=text),
        *(ToolCallBlock(call_id=c, name="bash") for c in calls),
    ]
    stop = "tool_use" if calls else "end_turn"
    return AssistantData(
        content=content, stop=stop, model=MODEL, timing=Timing(started=0)
    )


def result(call: str, text: str) -> ToolResultData:
    content = [TextBlock(text=text)]
    return ToolResultData(call_id=call, name="bash", status="ok", content=content)


def history(*turns: list) -> list[Entry]:
    """Entries with seq 1, 2, 3 ...; each list is a turn."""
    found: list[Entry] = []
    for number, turn in enumerate(turns, start=1):
        for data in turn:
            kind = {UserData: "user", AssistantData: "assistant"}.get(
                type(data), "tool_result"
            )
            if isinstance(data, HarnessData):
                kind = "harness"
            found.append(Entry(len(found) + 1, "root", number, kind, data, 0))
    return found


SHORT = [said("hi"), reply("hello")]


def test_the_oldest_turn_is_always_summarized() -> None:
    assert keep_point(history(SHORT), 1000) is None
    assert keep_point(history(SHORT, SHORT), 1000) == 3  # only the second
    assert keep_point(history(SHORT, SHORT, SHORT), 1000) == 3  # the last two


def test_what_does_not_fit_is_cut_between_steps() -> None:
    long = "x" * 3500  # 1,000 tokens
    work = [
        said("go"),
        reply("first", "a", "b"),
        result("a", long),
        result("b", long),
        reply("second", "c"),
        result("c", "done"),
        reply("end"),
    ]
    entries = history(SHORT, work)
    assert keep_point(entries, 5000) == 3  # the whole last turn
    # from the second step: never between a call and its result
    assert keep_point(entries, 500) == 7
    assert keep_point(entries, 2) is None  # not even the last step fits


def test_one_long_turn_keeps_its_latest_steps() -> None:
    work = [
        said("go"),
        reply("first", "a"),
        result("a", "x" * 7000),
        reply("second", "b"),
        result("b", "done"),
    ]
    assert keep_point(history(work), 500) == 4
    assert keep_point(history(work), 10_000) is None  # short: the summary replaces it


def test_a_history_sent_as_text_is_split_to_fit() -> None:
    parts = ["a" * 30, "b" * 30, "c" * 200]
    assert _pieces(parts, 100) == [f"{'a' * 30}\n\n{'b' * 30}", "c" * 100]
