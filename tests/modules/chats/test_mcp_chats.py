"""MCP servers while chats run: their tools in the snapshot, calls, sharing by scope, and what
happens when one dies or cannot start. The model is scripted; the servers are real."""

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path

import pytest
from chat_fake import entries, kinds, results, say, says, start, until, uses, watch
from fastapi.testclient import TestClient
from helpers import free_port
from provider_fake import Scripted

from protean import config
from protean.providers.adapter import ToolTurn

SERVER = Path(__file__).parents[2] / "runtime" / "servers" / "tools.py"


def servers(family: Path, *entries_: dict) -> None:
    """Give the lead these servers (harness ones run a copy of the test server)."""
    doc = json.loads((family / "family.json").read_text())
    doc["agents"]["mcps"] = list(entries_)
    (family / "family.json").write_text(json.dumps(doc))
    folder = family / "mcps" / "lead" / "tools"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(SERVER, folder / "server.py")


def harness(id: str = "kit", transport: str = "stdio", **more) -> dict:
    return {
        "id": id,
        "managedBy": "harness",
        "transport": transport,
        "command": sys.executable,
        "args": ["server.py"],
        "cwd": "tools",
        **more,
    }


def alive(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    return Path(f"/proc/{process}/status").read_text().find("State:\tZ") < 0


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_a_harness_server_is_listed_for_the_first_turn_and_called(
    client: TestClient, family: Path, model: Scripted, transport: str
) -> None:
    entry = harness(
        transport=transport, disabledTools=["die"], toolAliases={"add": "sum"}
    )
    servers(family, entry)
    model.tries += [
        uses(("kit__sum", {"a": 2, "b": 3}), ("kit__picture", {})),
        says("ok"),
    ]
    chat = start(client)
    watch(client, chat)
    first = entries(client, chat)[0]["data"]["hash"]
    offered = client.get(f"/api/chats/{chat}/snapshots/{first}").json()["tools"]
    names = [t["name"] for t in offered]
    assert names[0] == "bash" and "kit__sum" in names and "kit__die" not in names
    assert next(t for t in offered if t["name"] == "kit__sum")["original"] == "add"
    added, picture = results(client, chat)
    assert added["status"] == "ok" and added["content"][0]["text"] == "5"
    # the test model takes no images: it is told, not sent one
    assert (
        picture["content"][0]["text"] == "This is a PNG image; you can't view images."
    )
    assert [
        t.content[0] for t in model.requests[1].turns if isinstance(t, ToolTurn)
    ] == [
        "5",
        "This is a PNG image; you can't view images.",
    ]


def test_an_image_from_a_server_reaches_a_model_that_takes_images(
    client: TestClient, family: Path, model: Scripted
) -> None:
    servers(family, harness())
    settings = config.CONFIGURATION_DIR / "families" / "me_crew" / "lead.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": "claude-next", "contextWindow": 200000}))
    model.tries += [uses(("kit__picture", {})), says("a dot")]
    chat = start(client)
    watch(client, chat)
    (picture,) = results(client, chat)
    assert [b["type"] for b in picture["content"]] == ["text", "media"]


@pytest.mark.parametrize(
    ("scope", "shared"), [("chat", False), ("instance", False), ("all", True)]
)
def test_the_scope_says_who_shares_a_server(
    client: TestClient, family: Path, model: Scripted, scope: str, shared: bool
) -> None:
    servers(family, harness(scope=scope))
    model.tries += [
        uses(("kit__pid", {})),
        says("a"),
        uses(("kit__pid", {})),
        says("b"),
    ]
    one = start(client)
    watch(client, one)
    two = start(client)
    watch(client, two)
    pids = [results(client, chat)[0]["content"][0]["text"] for chat in (one, two)]
    assert (pids[0] == pids[1]) is shared


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_a_server_that_dies_is_said_to_be_down_and_back_at_the_next_call(
    client: TestClient, family: Path, model: Scripted, transport: str
) -> None:
    servers(family, harness(transport=transport))
    model.tries += [
        uses(("kit__die", {})),
        uses(("kit__add", {"a": 1, "b": 1})),
        says("done"),
    ]
    chat = start(client)
    watch(client, chat)
    died, again = results(client, chat)
    assert (
        died["status"] == "error"
        and "stopped while running this call" in died["content"][0]["text"]
    )
    assert again["content"][0]["text"] == "2"
    found = kinds(entries(client, chat))
    assert found.index("mcp_down") < found.index("mcp_up")


def test_a_server_that_cannot_start_is_said_to_be_so_and_leaves_no_tools(
    client: TestClient, family: Path, model: Scripted
) -> None:
    servers(family, harness(), harness("gone", command="no-such-program"))
    model.tries += [says("hm")]
    chat = start(client)
    watch(client, chat)
    found = entries(client, chat)
    assert kinds(found) == ["snapshot", "mcp_down", "user", "assistant"]
    assert "no-such-program" in found[1]["data"]["content"][0]["text"]
    tools = [t.name for t in model.requests[0].tools]
    assert "kit__add" in tools and not any(t.startswith("gone__") for t in tools)


def test_a_call_over_the_servers_time_limit_is_given_up(
    client: TestClient, family: Path, model: Scripted
) -> None:
    servers(family, harness())
    settings = config.CONFIGURATION_DIR / "families" / "me_crew" / "lead.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"mcpTimeouts": {"kit": 1}}))
    model.tries += [uses(("kit__slow", {"seconds": 30})), says("ok")]
    chat = start(client)
    watch(client, chat)
    (slow,) = results(client, chat)
    assert (
        slow["status"] == "error"
        and slow["content"][0]["text"] == "The call timed out after 1 s."
    )


def test_stop_closes_the_chats_servers(client: TestClient, family: Path, model) -> None:
    servers(family, harness())
    model.tries += [uses(("kit__pid", {})), uses(("kit__slow", {"seconds": 30}))]
    chat = start(client)
    until(lambda: len(results(client, chat)) == 1)
    process = int(results(client, chat)[0]["content"][0]["text"])
    time.sleep(0.2)
    client.post(f"/api/chats/{chat}/stop")
    assert results(client, chat)[1]["status"] == "interrupted"
    until(lambda: not alive(process), 5)


@contextlib.contextmanager
def serving() -> Generator[str]:
    """The test server, run by someone else (an external server)."""
    port = free_port()
    server = subprocess.Popen(
        [sys.executable, str(SERVER), "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(200):
            with (
                contextlib.suppress(OSError),
                socket.create_connection(("127.0.0.1", port), 0.1),
            ):
                break
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.terminate()
        server.wait(10)


def test_an_external_server_is_one_session_for_each_chat(
    client: TestClient, family: Path, model: Scripted
) -> None:
    with serving() as url:
        servers(family, {"id": "far", "managedBy": "external", "url": url})
        model.tries += [uses(("far__add", {"a": 20, "b": 22})), says("42")]
        chat = start(client)
        watch(client, chat)
        (added,) = results(client, chat)
        assert added["content"][0]["text"] == "42"
    model.tries += [uses(("far__add", {"a": 1, "b": 1})), says("?")]
    say(client, chat, "again")
    watch(client, chat)
    gone = results(client, chat)[-1]
    assert gone["status"] == "error" and "far" in gone["content"][0]["text"]
