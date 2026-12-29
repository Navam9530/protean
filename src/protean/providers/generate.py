"""A model's reply, with retries. Each try is recorded as its own `assistant` entry: a failed one
keeps what it said, for the screen, and is left out of requests."""

import asyncio
import random
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

from protean import config
from protean.chat.schemas import (
    AssistantData,
    Cost,
    ErrorInfo,
    ReplyBlock,
    TextBlock,
    Timing,
    ToolCallBlock,
    Usage,
)
from protean.chat.store import now_ms
from protean.providers.adapter import (
    Adapter,
    Block,
    Event,
    ProviderError,
    Request,
    Stop,
    Stopped,
    Target,
    TextDelta,
    ThinkingDelta,
    ToolDelta,
    ToolStart,
    UsageSeen,
    cut_off,
)
from protean.providers.schemas import ApiKey, OAuth


def cost_of(target: Target, usage: Usage) -> Cost:
    """The list price of a request. A ChatGPT plan is not charged it, and says so."""
    billing = "plan" if isinstance(target.connection.credential, OAuth) else "metered"
    price = target.info.cost if target.info else None
    if price is None or price.input is None or price.output is None:
        return Cost(billing=billing)
    read = price.input if price.cache_read is None else price.cache_read
    written = price.input if price.cache_write is None else price.cache_write
    total = (
        usage.input * price.input
        + usage.cache_read * read
        + usage.cache_write * written
        + usage.output * price.output
    )
    return Cost(usd=round(total / 1_000_000, 8), billing=billing)


def _error(target: Target, error: ProviderError) -> ErrorInfo:
    """What is kept of a failure. A provider's words could repeat the key: it is taken out."""
    info = ErrorInfo(code=error.code, message=error.message, native=error.native)
    credential = target.connection.credential
    secret = credential.key if isinstance(credential, ApiKey) else credential.access
    if not secret:
        return info
    return ErrorInfo.model_validate_json(info.model_dump_json().replace(secret, "***"))


class Try:
    """One try, filled in as it streams, so that Stop can keep what there is of it."""

    def __init__(self, target: Target, attempt: int) -> None:
        self.target = target
        self.attempt = attempt
        self.started = now_ms()
        self.clock = time.monotonic()
        self.first: float | None = None  # when the first of the reply arrived
        self.text: dict[int, str] = {}  # text still streaming, by block
        self.thinking: dict[
            int, str
        ] = {}  # these two are for the screen only: what is not
        self.calls: dict[
            int, tuple[str, str, str]
        ] = {}  # whole yet (id, name, arguments)
        self.blocks: dict[int, ReplyBlock] = {}
        self.usage = Usage()
        self.stopped: Stopped | None = None

    def add(self, event: Event) -> None:
        if self.first is None and isinstance(
            event, TextDelta | ThinkingDelta | ToolStart
        ):
            self.first = time.monotonic()
        match event:
            case TextDelta(index=index, text=text):
                self.text[index] = self.text.get(index, "") + text
            case ThinkingDelta(index=index, text=text):
                self.thinking[index] = self.thinking.get(index, "") + text
            case ToolStart(index=index, call_id=call_id, name=name):
                self.calls[index] = (call_id, name, "")
            case ToolDelta(index=index, text=text):
                call_id, name, args = self.calls.get(index, ("", "", ""))
                self.calls[index] = (call_id, name, args + text)
            case Block(index=index, block=block):
                self.blocks[index] = block
            case UsageSeen(usage=usage):
                self.usage = usage
            case Stopped():
                self.stopped = event

    def data(
        self,
        *,
        stop: Literal["interrupted"] | Stop | None = None,
        error: ProviderError | None = None,
    ) -> AssistantData:
        """The entry: `stop` is given only when the reply was cut off (`interrupted`)."""
        content = [  # thinking and calls that are not whole are left out
            self.blocks[i] if i in self.blocks else TextBlock(text=self.text[i])
            for i in sorted(self.blocks.keys() | self.text.keys())
        ]
        reason: Literal["interrupted", "error"] | Stop
        if error:
            reason = "error"
        else:
            reason = stop or (self.stopped.stop if self.stopped else "error")
            calls = any(isinstance(b, ToolCallBlock) for b in content)
            if reason == "end_turn" and calls:
                reason = "tool_use"  # some APIs say only that the reply ended
        first = None if self.first is None else round((self.first - self.clock) * 1000)
        return AssistantData(
            attempt=self.attempt,
            content=content,
            stop=reason,
            error=_error(self.target, error) if error else None,
            model=self.target.ref(),
            usage=self.usage,
            cost=cost_of(self.target, self.usage),
            timing=Timing(
                started=self.started,
                ttft_ms=first,
                duration_ms=round((time.monotonic() - self.clock) * 1000),
            ),
            request_id=error.request_id
            if error
            else self.stopped.request_id
            if self.stopped
            else None,
        )


def _delay(attempt: int, asked: float | None) -> float:
    if asked is not None:
        return max(asked, 0)
    wait = min(config.RETRY_DELAY * 2 ** (attempt - 1), config.MAX_RETRY_DELAY)
    return wait * random.uniform(0.75, 1.0)


def _again(error: ProviderError, attempt: int, failed: list[AssistantData]) -> bool:
    if not error.retryable or attempt >= config.MODEL_TRIES:
        return False
    if error.code.startswith(
        "rejected_"
    ):  # the thing is dropped once; the same again is final
        return all(d.error.code != error.code for d in failed[:-1] if d.error)
    return (error.retry_after or 0) <= config.MAX_RETRY_WAIT


async def generate(
    adapter: Adapter, build: Callable[[list[AssistantData]], Request]
) -> AsyncIterator[Any]:
    """Ask until there is a reply or no point in asking again. `build` makes the request, given the
    tries that failed so far. Yields, for each try: its `Try` (live, for Stop), the events as they
    come, and its `AssistantData` to record. The last `AssistantData` is the outcome."""
    failed: list[AssistantData] = []
    for attempt in range(1, config.MODEL_TRIES + 1):
        request = build(failed)
        reply = Try(request.target, attempt)
        yield reply
        try:
            async for event in adapter.stream(request):
                reply.add(event)
                yield event
            if reply.stopped is None:
                raise cut_off(request.target.title)
        except ProviderError as error:
            data = reply.data(error=error)
            yield data
            failed.append(data)
            if not _again(error, attempt, failed):
                return
            if not error.code.startswith("rejected_"):
                await asyncio.sleep(_delay(attempt, error.retry_after))
        else:
            yield reply.data()
            return
