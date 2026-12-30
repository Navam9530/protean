"""Driving chats through the API in tests: the model's scripted replies, and what a test asks."""

import asyncio
import time
from collections import defaultdict
from collections.abc import AsyncIterator

from fastapi.testclient import TestClient
from helpers import read_stream

from protean.chat.schemas import TextBlock, ToolCallBlock
from protean.providers.adapter import (
    Adapter,
    Block,
    Event,
    ProviderError,
    Request,
    Stop,
    Stopped,
    TextDelta,
)

FAMILY = "me_crew"


def says(text: str) -> list:
    return [TextDelta(0, text), Block(0, TextBlock(text=text)), Stopped("end_turn")]


def uses(*tools: tuple[str, dict], stop: Stop = "tool_use") -> list:
    """A reply that calls tools, by name with their arguments."""
    blocks = [
        Block(i, ToolCallBlock(call_id=f"c{i}", name=name, args=args))
        for i, (name, args) in enumerate(tools)
    ]
    return [*blocks, Stopped(stop)]


def calls(*commands: str, stop: Stop = "tool_use") -> list:
    """A reply that runs commands with bash."""
    return uses(*(("bash", {"command": c}) for c in commands), stop=stop)


class Cast(Adapter):
    """The models of a family's agents: each agent's tries are scripted by its system prompt, as
    several ask at once. A number in a script is a pause, in seconds."""

    def __init__(self) -> None:
        self.tries: dict[str, list] = defaultdict(list)
        self.requests: list[Request] = []

    def asked(self, system: str) -> list[Request]:
        return [r for r in self.requests if r.system == system]

    async def stream(self, request: Request) -> AsyncIterator[Event]:
        self.requests.append(request)
        for item in self.tries[request.system].pop(0):
            if isinstance(item, ProviderError):
                raise item
            if isinstance(item, int | float):
                await asyncio.sleep(item)
            else:
                yield item


def start(client: TestClient, text: str = "do it") -> str:
    made = client.post(f"/api/families/{FAMILY}/chats", json={"text": text})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def say(client: TestClient, chat: str, text: str) -> str:
    sent = client.post(f"/api/chats/{chat}/messages", json={"text": text})
    assert sent.status_code == 201, sent.text
    return sent.json()["id"]


def watch(client: TestClient, chat: str) -> list:
    """Every event until the agent has nothing more to do."""
    with client.stream("GET", f"/api/chats/{chat}/agents/root/events") as response:
        assert response.status_code == 200
        return read_stream(response, None)


def entries(client: TestClient, chat: str, agent: str = "root") -> list[dict]:
    got = client.get(f"/api/chats/{chat}/agents/{agent}/entries", params={"limit": 200})
    assert got.status_code == 200, got.text
    return got.json()["entries"]


def results(client: TestClient, chat: str, agent: str = "root") -> list[dict]:
    found = entries(client, chat, agent)
    return [e["data"] for e in found if e["type"] == "tool_result"]


def kinds(found: list[dict]) -> list[str]:
    return [
        e["data"].get("kind", e["type"]) if e["type"] == "harness" else e["type"]
        for e in found
    ]


def until(check, seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.02)
