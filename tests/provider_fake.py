"""Model providers that answer from a script: their streams as the SDKs read them, and an adapter
that needs no SDK at all (for what only cares about the events)."""

import asyncio
import json
from collections.abc import AsyncIterator, Coroutine, Sequence
from typing import Any

import httpx2

from protean.providers import clients
from protean.providers.adapter import Adapter, Event, ProviderError, Request, Target
from protean.providers.schemas import ApiKey, Connection, Provider

CONNECTION = "c" * 32


def connection(
    provider: Provider = "anthropic", base_url: str | None = None, id: str = CONNECTION
):
    return Connection(
        id=id,
        provider=provider,
        label="Work",
        credential=ApiKey(type="apiKey", key="sk-SECRET", base_url=base_url),
    )


def target(
    provider: Provider, model: str, effort: str | None = "medium", **kwargs
) -> Target:
    return Target(connection(provider, **kwargs), model, effort)


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run to the end and close the model client, which belongs to this loop."""

    async def go() -> Any:
        try:
            return await coro
        finally:
            await clients.close()

    return asyncio.run(go())


async def collect(stream: AsyncIterator[Any]) -> list[Any]:
    return [item async for item in stream]


def sse(events: list[dict], *, named: bool = False, end: str = "") -> httpx2.Response:
    """A provider's stream: one `data:` line per event, with `event:` where it names them."""
    lines = []
    for event in events:
        name = f"event: {event['type']}\n" if named else ""
        lines.append(f"{name}data: {json.dumps(event)}\n\n")
    return httpx2.Response(
        200,
        content="".join(lines) + end,
        headers={
            "content-type": "text/event-stream",
            "request-id": "req_1",
            "x-request-id": "req_1",
        },
    )


def body(route: Any, call: int = -1) -> dict:
    return json.loads(route.calls[call].request.content)


class Scripted(Adapter):
    """Plays one script for each try: its events, pausing for each number, then the error if it
    ends in one."""

    def __init__(self, *tries: Sequence[Event | ProviderError | float]) -> None:
        self.tries = list(tries)
        self.requests: list[Request] = []

    async def stream(self, request: Request) -> AsyncIterator[Event]:
        self.requests.append(request)
        for item in self.tries.pop(0):
            if isinstance(item, ProviderError):
                raise item
            if isinstance(item, int | float):
                await asyncio.sleep(item)
            else:
                yield item
