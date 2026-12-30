"""Hooks while chats run: what each is told, who the agent waits for, what is recorded, and what
Stop does. The model is scripted; the hooks are real commands."""

import json
from pathlib import Path

import pytest
from chat_fake import calls, entries, kinds, results, say, says, start, until, watch
from fastapi.testclient import TestClient
from provider_fake import Scripted

from protean import config
from protean.family.hook_events import EVENTS
from protean.runtime import loop

LOG = "cat >> events.jsonl; echo >> events.jsonl"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"


def hooks(family: Path, *entries_: dict) -> Path:
    """Give the lead these hooks; returns the folder of those with `cwd: log`."""
    doc = json.loads((family / "family.json").read_text())
    doc["agents"]["hooks"] = list(entries_)
    (family / "family.json").write_text(json.dumps(doc))
    folder = family / "hooks" / "lead" / "log"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def hook(event: str, action: str = LOG, id: str | None = None, **more) -> dict:
    return {
        "id": id or event.lower(),
        "event": event,
        "action": action,
        "cwd": "log",
        **more,
    }


def logged(folder: Path) -> list[dict]:
    path = folder / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def events(client: TestClient, chat: str) -> list[dict]:
    return [e["data"] for e in entries(client, chat) if e["type"] == "event"]


def test_every_event_of_a_turn_is_told_in_the_shape_it_has(
    client: TestClient, family: Path, model: Scripted
) -> None:
    names = [n for n in EVENTS if n not in ("agentEnd", "preCompact", "postCompact")]
    folder = hooks(family, *(hook(n, wait=True) for n in names))
    settings = config.CONFIGURATION_DIR / "families" / "me_crew" / "lead.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": "claude-next", "contextWindow": 200000}))
    model.tries += [calls(f"echo {PNG} | base64 -d"), says("A dot.")]
    chat = start(client, "look")
    watch(client, chat)
    told = logged(folder)
    for event in told:
        EVENTS[event["event"]].model_validate(event)
        assert (
            event["agentId"] == "lead"
            and event["instance"] == "root"
            and event["chatId"] == chat
        )
    assert [e["event"] for e in told] == [
        "agentStart",
        "turnStart",
        "preToolUse",
        "mediaStart",
        "mediaEnd",
        "postToolUse",
        "textStart",
        "textEnd",
        "turnEnd",
    ]
    by = {e["event"]: e for e in told}
    assert "turnId" not in by["agentStart"] and by["turnStart"]["turnId"] == "root-1"
    assert by["turnStart"]["input"] == {"text": "look", "attachments": []}
    assert by["preToolUse"]["tool"] == {
        "source": "harness",
        "name": "bash",
        "mcpId": None,
    }
    assert by["mediaEnd"]["sizeBytes"] > 0 and Path(by["mediaEnd"]["path"]).is_file()
    assert by["postToolUse"]["success"] is True
    assert by["postToolUse"]["output"]["media"][0]["mimeType"] == "image/png"
    assert by["textEnd"]["text"] == "A dot." and by["textEnd"]["completed"] is True
    end = by["turnEnd"]
    assert end["reason"] == "naturalEnd" and end["usage"]["inputTokens"] == 0


def test_the_agent_waits_only_for_the_hooks_that_say_so(
    client: TestClient, family: Path, model: Scripted
) -> None:
    folder = hooks(
        family,
        hook("preToolUse", "sleep 0.5; touch waited", id="slow", wait=True),
        hook("preToolUse", "sleep 1; touch beside", id="aside"),
    )
    there = f"test -f {folder}/waited && echo waited; test -f {folder}/beside || echo not-yet"
    model.tries += [calls(there), says("ok")]
    chat = start(client)
    watch(client, chat)  # it ends only when the last hook has
    assert results(client, chat)[0]["content"][0]["text"] == "waited\nnot-yet"
    assert (folder / "beside").exists()


def test_hooks_beside_run_one_at_a_time_in_the_order_things_happened(
    client: TestClient, family: Path, model: Scripted
) -> None:
    folder = hooks(
        family,
        hook("turnStart", f"sleep 0.4; {LOG}"),
        hook("turnEnd", LOG),
    )
    model.tries += [says("ok")]
    chat = start(client)
    watch(client, chat)
    assert [e["event"] for e in logged(folder)] == ["turnStart", "turnEnd"]


def test_a_hook_that_fails_is_recorded_and_stops_nothing(
    client: TestClient, family: Path, model: Scripted
) -> None:
    hooks(
        family,
        hook(
            "turnStart", 'echo "no $TOKEN here" >&2; exit 3', wait=True, env=["TOKEN"]
        ),
    )
    values = config.KEYS_DIR / "families" / "me_crew" / "hooks" / "lead"
    values.mkdir(parents=True)
    (values / "turnstart.json").write_text(json.dumps({"TOKEN": "s3cret-token"}))
    model.tries += [says("fine")]
    chat = start(client)
    watch(client, chat)
    began, ended = events(client, chat)
    assert (began["kind"], began["wait"]) == ("hook_start", True)
    assert (ended["kind"], ended["exitCode"], ended["stderr"]) == (
        "hook_end",
        3,
        "no *** here",
    )
    assert kinds(entries(client, chat))[-1] == "assistant"


def test_a_hook_over_its_time_limit_is_stopped(
    client: TestClient, family: Path, model: Scripted, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "HOOK_TIMEOUT", 0.3)
    hooks(family, hook("turnStart", "sleep 30", wait=True))
    model.tries += [says("ok")]
    chat = start(client)
    watch(client, chat)
    ended = events(client, chat)[-1]
    assert ended["kind"] == "hook_end" and "exitCode" not in ended


def test_stop_ends_the_turn_and_the_agent_and_the_next_message_resumes_it(
    client: TestClient, family: Path, model: Scripted
) -> None:
    folder = hooks(
        family, *(hook(n) for n in ("agentStart", "agentEnd", "turnEnd", "postToolUse"))
    )
    model.tries += [calls("sleep 30"), says("back")]
    chat = start(client)
    until(lambda: "assistant" in kinds(entries(client, chat)))
    client.post(f"/api/chats/{chat}/stop")
    until(lambda: len(logged(folder)) == 4)
    told = {e["event"]: e for e in logged(folder)}
    assert told["turnEnd"]["reason"] == "interrupted"
    assert (
        told["agentEnd"]["reason"] == "stopped" and told["agentEnd"]["resumed"] is False
    )
    assert told["postToolUse"]["success"] is False
    say(client, chat, "again")
    watch(client, chat)
    starts = [e for e in logged(folder) if e["event"] == "agentStart"]
    assert [e["resumed"] for e in starts] == [False, True]


def test_an_agent_that_could_not_start_before_is_not_told_it_is_resumed(
    client: TestClient, family: Path, model: Scripted
) -> None:
    folder = hooks(family, hook("agentStart", wait=True))
    settings = config.CONFIGURATION_DIR / "families" / "me_crew" / "lead.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("not json")
    chat = start(client, "one")
    watch(client, chat)
    assert not logged(folder)  # its first turn never got going

    settings.unlink()
    model.tries += [says("Hi.")]
    say(client, chat, "two")
    watch(client, chat)
    assert [e["resumed"] for e in logged(folder)] == [False]

    assert client.portal
    client.portal.call(loop.shutdown)  # Protean is closed, and opened again
    model.tries += [says("Hi again.")]
    say(client, chat, "three")
    watch(client, chat)
    assert [e["resumed"] for e in logged(folder)] == [False, True]
