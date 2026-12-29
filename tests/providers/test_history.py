"""What a request is built from a chat's history, for the model it goes to."""

from typing import Literal

import pytest
from provider_fake import CONNECTION, target

from protean.chat.schemas import (
    AssistantData,
    ErrorInfo,
    HarnessData,
    MediaBlock,
    ModelRef,
    Native,
    TextBlock,
    ThinkingBlock,
    Timing,
    ToolCallBlock,
    ToolDef,
    ToolResultData,
    UserData,
)
from protean.chat.store import Context, Entry
from protean.providers.adapter import Media, ModelTurn, Notice, ToolTurn, UserTurn
from protean.providers.history import NO_RESULT, REFUSED, build_request

CLAUDE = target("anthropic", "claude-opus-5-6")
BASH = ToolDef(name="bash", input_schema={"type": "object"})
TYPES = {
    UserData: "user",
    AssistantData: "assistant",
    ToolResultData: "tool_result",
    HarnessData: "harness",
}


COMPACTION = None  # where a compaction's rows are: a position with no entry


def history(*items, summary: str | None = None) -> Context:
    """Entries numbered in order, as the store gives them."""
    entries = [
        Entry(seq, "root", 1, TYPES[type(data)], data, 1)
        for seq, data in enumerate(items, start=1)
        if data is not COMPACTION
    ]
    compacted = 1 + items.index(COMPACTION) if COMPACTION in items else 0
    return Context(summary, entries, compacted)


def request(
    context: Context, to=CLAUDE, *, tools=(BASH,), failed=(), blob=lambda _: b"bytes"
):
    return build_request(
        context,
        to,
        system="be brief",
        tools=list(tools),
        cache_key="chat:root",
        blob=blob,
        failed=failed,
    )


def said(text: str) -> UserData:
    return UserData(content=[TextBlock(text=text)])


def signed(to=CLAUDE, **data) -> Native:
    return to.native(data or {"signature": "s"})


def replied(*blocks, to=CLAUDE, stop=None, error=None) -> AssistantData:
    calls = any(isinstance(b, ToolCallBlock) for b in blocks)
    return AssistantData(
        content=list(blocks),
        stop=stop or ("error" if error else "tool_use" if calls else "end_turn"),
        error=ErrorInfo(code=error, message="no") if error else None,
        model=ModelRef(
            connection=to.connection.id,
            provider=to.provider,
            api=to.api,
            name=to.model,
            effort="medium",
        ),
        timing=Timing(started=1),
    )


def call(call_id: str = "t1", native: Native | None = None) -> ToolCallBlock:
    return ToolCallBlock(
        call_id=call_id, name="bash", args={"command": "ls"}, native=native
    )


def result(
    call_id: str = "t1",
    text: str = "a.txt",
    status: Literal["ok", "error", "interrupted"] = "ok",
) -> ToolResultData:
    return ToolResultData(
        call_id=call_id, name="bash", status=status, content=[TextBlock(text=text)]
    )


def thought(to=CLAUDE, text: str = "hm") -> ThinkingBlock:
    return ThinkingBlock(text=text, native=signed(to))


def kinds(turns) -> list[str]:
    return [type(t).__name__ for t in turns]


def thinking_of(turns) -> list[str]:
    return [
        b.text
        for t in turns
        if isinstance(t, ModelTurn)
        for b in t.blocks
        if b.type == "thinking"
    ]


def test_the_model_that_made_a_reply_gets_its_thinking_and_ids_back() -> None:
    context = history(said("list"), replied(thought(), call()), result())
    made = request(context)
    assert kinds(made.turns) == ["UserTurn", "ModelTurn", "ToolTurn"]
    assert thinking_of(made.turns) == ["hm"]
    assert made.turns[2] == ToolTurn("t1", "bash", ["a.txt"])
    assert made.cache_key != "chat:root" and len(made.cache_key) == 32


@pytest.mark.parametrize(
    "to",
    [
        target("openai", "gpt-new"),
        target("google", "gemini-x"),
        target("anthropic", "claude-opus-5-6", id="d" * 32),  # another key
    ],
)
def test_another_provider_or_key_gets_the_calls_without_thinking_or_signatures(
    to,
) -> None:
    context = history(said("list"), replied(thought(), call(native=signed())), result())
    made = request(context, to)
    assert thinking_of(made.turns) == []
    reply = made.turns[1]
    assert [b.native for b in reply.blocks] == [None]
    assert kinds(made.turns) == ["UserTurn", "ModelTurn", "ToolTurn"]


def test_results_go_in_the_order_of_the_calls_and_a_lost_one_is_said_to_be() -> None:
    context = history(
        said("go"),
        replied(call("a"), call("b"), call("c")),
        result("b", "second"),
        result("a", "first"),
    )
    turns = request(context).turns[2:]
    assert [(t.call_id, t.content, t.error) for t in turns] == [
        ("a", ["first"], False),
        ("b", ["second"], False),
        ("c", [NO_RESULT], True),
    ]


def test_a_stopped_reply_keeps_its_text_and_loses_calls_that_never_ran() -> None:
    context = history(
        said("go"),
        replied(TextBlock(text="Looking"), call("a"), call("b"), stop="interrupted"),
        result("a", status="interrupted"),
        replied(thought(), stop="interrupted"),  # only thinking: nothing to send
    )
    made = request(context)
    assert kinds(made.turns) == ["UserTurn", "ModelTurn", "ToolTurn"]
    assert [b.type for b in made.turns[1].blocks] == ["text", "tool_call"]
    assert made.turns[2].error


def test_failed_tries_are_left_out_and_so_are_their_words() -> None:
    context = history(
        said("go"),
        replied(TextBlock(text="half"), error="network"),
        replied(TextBlock(text="\n\n"), TextBlock(text="done")),
    )
    made = request(context)
    assert [
        b.text for t in made.turns if isinstance(t, ModelTurn) for b in t.blocks
    ] == ["done"]


def test_after_a_refusal_the_reply_and_what_it_was_given_are_not_sent_again() -> None:
    context = history(
        said("first"),
        replied(thought(), call()),
        result(text="something odd"),
        replied(TextBlock(text="No."), stop="refusal"),
        said("carry on"),
    )
    made = request(context)
    assert kinds(made.turns) == ["UserTurn", "ModelTurn", "ToolTurn", "UserTurn"]
    assert made.turns[2].content == [REFUSED]
    assert thinking_of(made.turns) == ["hm"]  # nothing before it changed


def test_thinking_is_left_out_of_what_a_compaction_kept_for_claude_and_openai() -> None:
    context = history(
        said("kept"),
        replied(thought(text="before"), TextBlock(text="one")),
        COMPACTION,
        HarnessData(kind="family", content=[TextBlock(text="<family>f</family>")]),
        said("new"),
        replied(thought(text="after"), TextBlock(text="two")),
        summary="what happened",
    )
    made = request(context)
    assert [
        t.content for t in made.turns[:3]
    ] == [  # what the agent has, then what happened
        ["<family>f</family>"],
        ["<summary>\nwhat happened\n</summary>"],
        ["kept"],
    ]
    assert thinking_of(made.turns) == ["after"]
    gemini = target("google", "gemini-x")
    theirs = history(
        said("kept"),
        replied(thought(gemini), TextBlock(text="one"), to=gemini),
        COMPACTION,
        summary="s",
    )
    assert thinking_of(request(theirs, gemini).turns) == [
        "hm"
    ]  # Gemini does not tie it


def test_thinking_made_before_the_tools_or_prompt_changed_is_left_out() -> None:
    context = history(
        said("x"),
        replied(thought(text="old"), TextBlock(text="a")),
        said("y"),
        replied(thought(text="new"), TextBlock(text="b")),
    )
    changed = Context(None, context.entries, changed=3)
    assert thinking_of(request(changed).turns) == ["new"]


def test_an_image_a_model_cannot_take_is_a_note_and_unbinds_the_thinking_after_it() -> (
    None
):
    image = UserData(content=[MediaBlock(blob="h", mime_type="image/png")])
    context = history(
        said("hi"),
        replied(thought(), TextBlock(text="a")),
        image,
        replied(thought(text="seen"), TextBlock(text="b")),
    )
    assert request(context).turns[2] == UserTurn([Media("image/png", b"bytes")])
    blind = target("openai", "gpt-4o")  # text only in the test catalogue
    made = request(context, blind)
    assert made.turns[2].content == [
        "[An image is left out: this model can't be sent it.]"
    ]
    # back on a model that reads it, the reply made without it keeps its thinking no more
    same_key = history(
        said("hi"),
        image,
        replied(
            thought(text="blind"), TextBlock(text="b"), to=target("openai", "gpt-4o")
        ),
    )
    assert (
        thinking_of(request(same_key, target("openai", "gpt-new-vision")).turns) == []
    )
    missing = request(context, blob=lambda _: None)
    assert missing.turns[2].content == ["[An image is missing from this chat.]"]


def test_what_a_provider_rejected_is_left_out_from_then_on() -> None:
    image = UserData(content=[MediaBlock(blob="h", mime_type="image/png")])
    context = history(
        image,
        replied(thought(), TextBlock(text="a")),
        replied(error="rejected_images"),
        said("again"),
    )
    made = request(context)
    assert made.turns[0].content == [
        "[An image is left out: the provider rejected it.]"
    ]
    assert thinking_of(made.turns) == []

    old = history(
        said("x"),
        replied(thought(), TextBlock(text="a")),
        replied(error="rejected_thinking"),
    )
    assert thinking_of(request(old).turns) == []
    assert "thinking" not in request(old).without  # only for the try made now
    now = request(history(said("x")), failed=[replied(error="rejected_thinking")])
    assert "thinking" in now.without


def test_an_effort_a_model_rejected_is_not_asked_again() -> None:
    context = history(
        said("x"), replied(error="rejected_effort"), replied(error="rejected_summary")
    )
    assert request(context).without == {"effort", "summary"}
    other = target("anthropic", "claude-opus-5-6", effort="low")
    assert request(context, other).without == {"summary"}


def test_notices_are_their_own_and_context_is_the_users() -> None:
    context = history(
        HarnessData(kind="interrupted", content=[TextBlock(text="You were stopped.")]),
        HarnessData(kind="job_done", content=[TextBlock(text="job-1 done")]),
    )
    assert request(context).turns == [
        Notice("You were stopped.", "interrupted"),
        UserTurn(["job-1 done"]),
    ]


def test_with_no_tools_old_calls_and_results_are_text() -> None:
    context = history(said("go"), replied(thought(), call()), result())
    turns = request(context, tools=[]).turns
    assert kinds(turns) == ["UserTurn", "ModelTurn", "UserTurn"]
    assert turns[1].blocks == [TextBlock(text='[Called bash with {"command": "ls"}]')]
    assert turns[2].content == ["[Result of bash]", "a.txt"]


def test_long_output_keeps_its_head_and_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("protean.config.TOOL_OUTPUT_CHARS", 10)
    context = history(
        said("go"), replied(call()), result(text="abcde" + "x" * 30 + "vwxyz")
    )
    assert request(context).turns[2].content == [
        "abcde\n\n[... 30 characters left out ...]\n\nvwxyz"
    ]


def test_ids_fit_every_provider_and_are_not_repeated() -> None:
    context = history(
        said("go"),
        replied(call("functions.bash:0")),
        result("functions.bash:0"),
        replied(call("functions.bash:0")),
        result("functions.bash:0"),
    )
    turns = request(context).turns
    first, second = turns[2].call_id, turns[4].call_id
    assert first != second and second == f"{first}_2"
    assert turns[1].blocks[0].call_id == first and turns[3].blocks[0].call_id == second
    assert CONNECTION not in first
