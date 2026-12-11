import pytest
from pydantic import ValidationError

from protean.family.hook_events import EVENT_NAMES, EVENTS

ENVELOPE = {"event": "x", "chatId": "c1", "agentId": "lead", "turnId": "t1"}
MODEL = {"provider": "anthropic", "name": "m"}
INPUT = {"text": "hi", "attachments": []}
USAGE = {"inputTokens": 1, "outputTokens": 2, "cachedTokens": None, "cost": None}
TOOL = {"source": "mcp", "name": "write_file", "mcpId": "fs"}

KEYS = {
    "agentStart": {"resumed": False},
    "agentEnd": {"resumed": False, "reason": "released", "durationMs": 1},
    "turnStart": {"model": MODEL, "input": INPUT},
    "turnEnd": {
        "model": MODEL,
        "input": INPUT,
        "reason": "naturalEnd",
        "error": None,
        "usage": USAGE,
        "durationMs": 1,
    },
    "textStart": {"thinking": True},
    "textEnd": {"thinking": True, "text": "t", "completed": True, "durationMs": 1},
    "mediaStart": {"id": "m1", "mimeType": "audio/wav", "direction": "output"},
    "mediaEnd": {
        "id": "m1",
        "mimeType": "audio/wav",
        "direction": "output",
        "path": "/m1.wav",
        "sizeBytes": 3,
        "completed": True,
        "durationMs": 1,
    },
    "preToolUse": {"id": "call1", "tool": TOOL, "input": {"path": "a"}},
    "postToolUse": {
        "id": "call1",
        "tool": TOOL,
        "input": {"path": "a"},
        "success": True,
        "output": {"text": "ok", "media": []},
        "error": None,
        "durationMs": 1,
    },
    "preCompact": {"reason": "automatic", "tokensBefore": 10},
    "postCompact": {
        "reason": "automatic",
        "tokensBefore": 10,
        "tokensAfter": 2,
        "success": True,
        "error": None,
        "durationMs": 1,
    },
}


def payload(name: str, **more) -> dict:
    return {**ENVELOPE, "event": name, **KEYS[name], **more}


def test_there_are_twelve_events() -> None:
    assert len(EVENT_NAMES) == 12 and set(KEYS) == set(EVENT_NAMES)


@pytest.mark.parametrize("name", EVENT_NAMES)
def test_each_event_round_trips_in_camel_case(name) -> None:
    event = EVENTS[name].model_validate(payload(name))
    dumped = event.model_dump(by_alias=True)
    assert dumped["event"] == name and dumped["chatId"] == "c1"
    assert all(key in dumped for key in KEYS[name])


@pytest.mark.parametrize("name", EVENT_NAMES)
def test_a_harness_may_add_keys(name) -> None:
    event = EVENTS[name].model_validate(payload(name, myHarnessThing=1))
    assert event.model_dump(by_alias=True)["myHarnessThing"] == 1


@pytest.mark.parametrize("name", EVENT_NAMES)
def test_every_required_key_is_required(name) -> None:
    for key in KEYS[name]:
        data = payload(name)
        del data[key]
        # error, usage cost and similar nullable keys may be left out; the rest may not
        if key in ("error",):
            continue
        with pytest.raises(ValidationError):
            EVENTS[name].model_validate(data)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("agentStart", "agentEnd"),
        ("turnStart", "turnEnd"),
        ("textStart", "textEnd"),
        ("mediaStart", "mediaEnd"),
        ("preToolUse", "postToolUse"),
        ("preCompact", "postCompact"),
    ],
)
def test_an_end_event_repeats_the_keys_of_its_start(start, end) -> None:
    assert set(EVENTS[start].model_fields) - {"event"} <= set(EVENTS[end].model_fields)
    assert "duration_ms" in EVENTS[end].model_fields


def test_turn_id_is_optional() -> None:
    data = payload("agentStart")
    del data["turnId"]
    assert EVENTS["agentStart"].model_validate(data).turn_id is None


def test_an_agent_end_says_why_the_instance_is_gone() -> None:
    for reason in ("released", "stopped", "appClosed"):
        data = payload("agentEnd", reason=reason)
        assert EVENTS["agentEnd"].model_validate(data).reason == reason
    with pytest.raises(ValidationError):
        EVENTS["agentEnd"].model_validate(payload("agentEnd", reason="chatClosed"))
