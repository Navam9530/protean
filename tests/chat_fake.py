"""Driving chats through the API in tests: the model's scripted replies, and what a test asks."""

import time

from fastapi.testclient import TestClient
from helpers import read_stream

from protean.chat.schemas import TextBlock, ToolCallBlock
from protean.providers.adapter import Block, Stop, Stopped, TextDelta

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


def entries(client: TestClient, chat: str) -> list[dict]:
    return client.get(f"/api/chats/{chat}/agents/root/entries").json()["entries"]


def results(client: TestClient, chat: str) -> list[dict]:
    return [e["data"] for e in entries(client, chat) if e["type"] == "tool_result"]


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
