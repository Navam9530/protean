"""Retries, what is recorded of each try, what Stop keeps, and the cost."""

import asyncio

import pytest
from provider_fake import CONNECTION, Scripted, collect, target

from protean.chat.schemas import (
    AssistantData,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    Usage,
)
from protean.providers import catalogue
from protean.providers import generate as module
from protean.providers.adapter import (
    Block,
    ProviderError,
    Request,
    Stopped,
    Target,
    TextDelta,
    ThinkingDelta,
    ToolStart,
    UsageSeen,
)
from protean.providers.generate import Try, cost_of, generate
from protean.providers.schemas import Connection, OAuth

FABLE = target("anthropic", "claude-fable-5-2")


def build(failed: list[AssistantData]) -> Request:
    return Request(FABLE, "s", [], [], "key")


def replied(text: str = "done") -> list:
    return [
        TextDelta(0, text),
        Block(0, TextBlock(text=text)),
        Stopped("end_turn", "req_2"),
    ]


def busy(code: str = "overloaded", **kwargs) -> ProviderError:
    return ProviderError(code, "busy", retryable=True, **kwargs)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """How long each retry would have waited."""
    seen: list[float] = []

    async def sleep(seconds: float) -> None:
        seen.append(seconds)

    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    return seen


def run(adapter: Scripted) -> list[AssistantData]:
    items = asyncio.run(collect(generate(adapter, build)))
    return [i for i in items if isinstance(i, AssistantData)]


def test_a_busy_provider_is_asked_again_and_every_try_is_recorded(waits) -> None:
    tries = run(
        Scripted([TextDelta(0, "Hal"), busy()], [busy(retry_after=7)], replied())
    )
    assert [(t.attempt, t.stop) for t in tries] == [
        (1, "error"),
        (2, "error"),
        (3, "end_turn"),
    ]
    assert (
        tries[0].content == [TextBlock(text="Hal")]
        and tries[0].error
        and tries[0].error.code == "overloaded"
    )
    assert tries[2].request_id == "req_2"
    assert 0.5 < waits[0] <= 1.0 and waits[1] == 7


def test_it_gives_up_after_five_tries_and_at_once_on_what_will_not_change(
    waits,
) -> None:
    assert len(run(Scripted(*[[busy()]] * 5))) == 5
    assert len(waits) == 4
    for error in (ProviderError("auth", "no"), busy(retry_after=3600)):
        assert len(run(Scripted([error]))) == 1


def test_a_rejected_part_is_dropped_once_without_waiting(waits) -> None:
    adapter = Scripted([busy("rejected_thinking")], [busy("rejected_thinking")])
    seen: list[list[str]] = []

    def note(failed: list[AssistantData]) -> Request:
        seen.append([t.error.code for t in failed if t.error])
        return build(failed)

    items = asyncio.run(collect(generate(adapter, note)))
    assert seen == [[], ["rejected_thinking"]] and not waits
    assert isinstance(items[-1], AssistantData) and items[-1].stop == "error"


def test_a_reply_that_ends_with_no_end_is_tried_again(waits) -> None:
    tries = run(Scripted([TextDelta(0, "a")], replied()))
    assert [t.stop for t in tries] == ["error", "end_turn"]
    assert tries[0].error and tries[0].error.code == "network"


def test_a_call_makes_the_end_a_tool_use() -> None:
    call = ToolCallBlock(call_id="a", name="bash")
    (only,) = run(Scripted([Block(0, call), Stopped("end_turn")]))
    assert only.stop == "tool_use"


def test_stop_keeps_the_text_so_far_and_whole_blocks_only() -> None:
    reply = Try(FABLE, 1)
    for event in (
        UsageSeen(Usage(input=9)),
        Block(0, ThinkingBlock(text="whole", native=FABLE.native({"signature": "s"}))),
        ThinkingDelta(1, "half a thought"),
        TextDelta(2, "Writing the "),
        TextDelta(2, "answer"),
        ToolStart(3, "a", "bash"),  # its arguments never finished
    ):
        reply.add(event)
    kept = reply.data(stop="interrupted")
    assert kept.stop == "interrupted" and kept.usage.input == 9
    assert [b.type for b in kept.content] == ["thinking", "text"]
    assert kept.content[1] == TextBlock(text="Writing the answer")


def test_the_cost_is_the_list_price_and_a_plan_says_so(monkeypatch) -> None:
    used = Usage(
        input=1_000_000, cache_read=1_000_000, cache_write=1_000_000, output=1_000_000
    )
    assert cost_of(FABLE, used).usd is None  # the test catalogue has no prices
    priced = catalogue.Model.model_validate(
        {
            "name": "M",
            "tools": True,
            "reasoning": True,
            "modalities": {"input": ["text"], "output": ["text"]},
            "limit": {"context": 1, "output": 1},
            "cost": {"input": 1.0, "output": 10.0, "cacheRead": 0.1},  # no write price
        }
    )
    monkeypatch.setattr(Target, "info", property(lambda _: priced))
    cost = cost_of(FABLE, used)
    assert (cost.usd, cost.billing) == (12.1, "metered")  # writing is priced as input
    plan = Connection(
        id=CONNECTION,
        provider="openai",
        label="Plan",
        credential=OAuth(type="oauth", access="a", refresh="r", client_id="c"),
    )
    assert cost_of(Target(plan, "gpt-new"), used).billing == "plan"


def test_a_key_the_provider_repeats_is_not_kept() -> None:
    echo = ProviderError(
        "auth", "bad key sk-SECRET", native={"body": {"key": "sk-SECRET"}}
    )
    (only,) = run(Scripted([echo]))
    assert only.error and only.error.message == "bad key ***"
    assert "sk-SECRET" not in only.model_dump_json()
