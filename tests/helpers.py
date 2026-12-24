"""Family fixtures shared by the marketplace and draft tests."""

import asyncio
import io
import json
import os
import socket
import subprocess
import zipfile
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import httpx2

from protean.core import network
from protean.providers.catalogue import Catalogue


def family(**changes) -> dict:
    base = {
        "$schema": "https://agentsmp.com/schemas/family/v1.json",
        "schemaVersion": 1,
        "familyVersion": "0.1.0",
        "agents": {
            "id": "lead",
            "name": "lead",
            "description": "Splits the review.",
            "mcps": [],
            "skills": [],
            "sub-agents": [
                {
                    "id": "reviewer",
                    "name": "reviewer",
                    "description": "Reads one diff.",
                    "mcps": [],
                    "skills": [],
                    "sub-agents": [],
                }
            ],
        },
    }
    return {**base, **changes}


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run a coroutine to its end and close the shared HTTP client in the same loop: the client
    belongs to the loop that first used it."""

    async def go() -> Any:
        try:
            return await coro
        finally:
            await network.close()

    return asyncio.run(go())


def make_zip(files: dict[str, str | bytes], top: str = "me-code-crew-abc123") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for path, content in files.items():
            z.writestr(f"{top}/{path}" if top else path, content)
    return buf.getvalue()


def good_files(**extra) -> dict[str, str | bytes]:
    return {
        "family.json": json.dumps(family()),
        "prompts/lead.md": "You lead.",
        "prompts/reviewer.md": "You review.",
        "LICENSE": "MIT",
        "README.md": "# Code crew",
        **extra,
    }


def make_import(
    home: Path, files: dict[str, str | bytes], import_id: str = "a" * 32
) -> str:
    folder = home / "imports" / import_id
    for path, content in files.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())
    return import_id


Events = list[tuple[str, dict]]


def parse_events(text: str) -> Events:
    events = []
    for block in text.strip().split("\n\n"):
        event, data = block.split("\n")
        events.append(
            (event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        )
    return events


def read_stream(response: httpx2.Response, person) -> Events:
    """Read a server-sent stream to its end, doing `person` with the data of each `url` event (what
    the person does in the browser while the sign-in waits)."""
    found: Events = []
    name = ""
    for line in response.iter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            data = json.loads(line.removeprefix("data: "))
            found.append((name, data))
            if name == "url":
                person(data)
    return found


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def small_catalogue() -> Catalogue:
    """A catalogue of a few models, so that no test depends on what the shipped one lists."""

    def model(context: int, **more) -> dict:
        return {
            "name": "M",
            "tools": True,
            "reasoning": False,
            "modalities": {"input": ["text"], "output": ["text"]},
            "limit": {"context": context, "output": 1000},
            **more,
        }

    return Catalogue.model_validate(
        {
            "anthropic": {
                "name": "Anthropic",
                "models": {
                    "claude-fable-5-2": model(1_000_000, reasoning=True, preferred=True)
                },
            },
            "openai": {
                "name": "OpenAI",
                "models": {
                    "gpt-new": model(400_000, preferred=True),
                    "gpt-4o": model(128_000),
                    "gpt-old": model(128_000, deprecated=True),
                },
            },
            "google": {"name": "Google", "models": {"gemini-x": model(1_000_000)}},
        }
    )


def add_default_model() -> None:
    """A connection with a default model, so a save is never blocked on
    `protean.family.settings` in tests that are not about it."""
    from protean.providers import connections as connections_store
    from protean.providers.schemas import ApiKey, Connection

    connections_store.add(
        Connection(
            id="a" * 32,
            provider="anthropic",
            label="Test",
            credential=ApiKey(type="apiKey", key="sk-test-00000000000000000000000"),
            default=True,
            default_model="claude-fable-5-2",
        )
    )


def alive(pid: int) -> bool:
    """Running, not just waiting to be reaped."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        check=False,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _asked(client, url: str, group: str, names: list[str]) -> dict:
    """Each of `names` asked for on its own, as an eye button does."""
    return {n: client.post(f"{url}/{group}/{n}").json()["value"] for n in names}


def _stored(client, url: str) -> tuple[dict, str, str]:
    """What the family says has a value, and the agent and item the address is about."""
    family, rest = url.split("/agents/")
    agent_id, _, item_id, _ = rest.split("/")
    return client.get(family).json()["stored"], agent_id, item_id


def mcp_values(client, url: str) -> dict:
    """All the kept values of one server. `url` ends in ".../mcps/<id>/values"."""
    stored, agent_id, mcp_id = _stored(client, url)
    names = stored["mcps"].get(agent_id, {}).get(mcp_id, {})
    secret = client.post(f"{url}/oauth/clientSecret").json()["value"]
    return {
        "clientHeaders": _asked(client, url, "headers", names.get("clientHeaders", [])),
        "serverEnv": _asked(client, url, "env", names.get("serverEnv", [])),
        "oauthClientSecret": secret,
    }


def env_values(client, url: str) -> dict:
    """All the kept values of one skill or hook. `url` ends in ".../<kind>/<id>/values"."""
    stored, agent_id, item_id = _stored(client, url)
    kind = url.split("/")[-3]
    names = stored[kind].get(agent_id, {}).get(item_id, [])
    return _asked(client, url, "env", names)
