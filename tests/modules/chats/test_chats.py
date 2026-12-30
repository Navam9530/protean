"""Chats through the API: turns, tools run with real bash, messages that arrive meanwhile, Stop,
and watching. The model is scripted."""

import contextlib
import json
import time
from pathlib import Path

import pytest
from chat_fake import FAMILY, calls, entries, kinds, say, says, start, until, watch
from fastapi.testclient import TestClient
from helpers import family as family_doc
from provider_fake import Scripted

from protean import config
from protean.chat import chats, index, store
from protean.chat.schemas import TextBlock, UserData
from protean.providers import connections
from protean.providers.adapter import (
    Notice,
    ProviderError,
    TextDelta,
    ToolTurn,
    UserTurn,
)
from protean.runtime import context, live, loop

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"


def test_a_chat_starts_with_the_prompt_and_tools_and_records_the_reply(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("Hello.")]
    chat = start(
        client, "Look at the release notes please, and tell me what changed since May"
    )
    events = watch(client, chat)
    assert events[0][0] == "page" and events[-1] == ("done", {})

    found = entries(client, chat)
    assert kinds(found) == ["snapshot", "user", "assistant"]
    assert (
        found[2]["data"]["stop"] == "end_turn"
        and found[2]["data"]["cost"]["billing"] == "metered"
    )
    snapshot = client.get(
        f"/api/chats/{chat}/snapshots/{found[0]['data']['hash']}"
    ).json()
    assert snapshot["system"] == "You lead."
    # the root is persistent: its commands may run in the background
    assert [t["name"] for t in snapshot["tools"]] == ["bash", "get_state", "stop"]
    request = model.requests[0]
    assert request.system == "You lead." and request.target.model == "claude-fable-5-2"
    assert request.turns == [
        UserTurn(
            ["Look at the release notes please, and tell me what changed since May"]
        )
    ]

    with contextlib.closing(index.open_index()) as db:  # a reader of its own
        row = index.get(db, chat)
    assert (
        row
        and row.title == "Look at the release notes please, and tell me what changed…"
    )
    assert row.updated >= row.created
    assert (chats.folder(FAMILY, chat) / "chat.db.bak").exists()


def test_calls_run_with_bash_and_their_results_go_back(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [calls("echo one", "echo two >&2; exit 2"), says("done")]
    chat = start(client)
    watch(client, chat)
    found = entries(client, chat)
    assert kinds(found) == [
        "snapshot",
        "user",
        "assistant",
        "tool_result",
        "tool_result",
        "assistant",
    ]
    results = {
        e["data"]["callId"]: e["data"] for e in found if e["type"] == "tool_result"
    }
    assert results["c0"]["content"][0]["text"] == "one"
    assert results["c0"]["status"] == "ok" and results["c0"]["detail"] == {
        "exitCode": 0
    }
    assert results["c1"]["content"][0]["text"] == "two\nExit code 2"
    assert results["c1"]["status"] == "error"
    sent = model.requests[1].turns
    assert [t.content for t in sent if isinstance(t, ToolTurn)] == [
        ["one"],
        ["two\nExit code 2"],
    ]


def test_an_image_printed_reaches_a_model_that_takes_images(
    client: TestClient, family: Path, model: Scripted
) -> None:
    settings = config.CONFIGURATION_DIR / "families" / FAMILY / "lead.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": "claude-next", "contextWindow": 200000}))
    model.tries += [calls(f"echo {PNG} | base64 -d"), says("A dot.")]
    chat = start(client)
    watch(client, chat)
    result = next(
        e["data"] for e in entries(client, chat) if e["type"] == "tool_result"
    )
    text, image = result["content"]
    assert text["text"].startswith("Image attached (PNG")
    assert image["mimeType"] == "image/png"
    got = client.get(f"/api/chats/{chat}/blobs/{image['blob']}")
    assert got.headers["content-type"] == "image/png" and got.content.startswith(
        b"\x89PNG"
    )
    snapshot_hash = entries(client, chat)[0]["data"]["hash"]
    tools = client.get(f"/api/chats/{chat}/snapshots/{snapshot_hash}").json()["tools"]
    assert "by running `cat` on the file" in tools[0]["description"]


def test_a_message_sent_meanwhile_is_read_after_the_results(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [calls("sleep 0.6; echo slept"), says("ok, both")]
    chat = start(client)
    until(lambda: "assistant" in kinds(entries(client, chat)))
    say(client, chat, "also this")
    watch(client, chat)
    found = entries(client, chat)
    assert kinds(found) == [
        "snapshot",
        "user",
        "assistant",
        "tool_result",
        "user",
        "assistant",
    ]
    assert {e["turn"] for e in found} == {1}
    assert [type(t).__name__ for t in model.requests[1].turns][-2:] == [
        "ToolTurn",
        "UserTurn",
    ]


def test_a_waiting_message_can_be_taken_back(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [calls("sleep 0.6"), says("done")]
    chat = start(client)
    until(lambda: "assistant" in kinds(entries(client, chat)))
    waiting = say(client, chat, "never mind")
    assert client.delete(f"/api/chats/{chat}/messages/{waiting}").status_code == 204
    assert client.delete(f"/api/chats/{chat}/messages/{waiting}").status_code == 409
    watch(client, chat)
    assert kinds(entries(client, chat)).count("user") == 1


def test_stop_keeps_what_is_done_and_gives_back_what_waits(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [calls("echo begun; sleep 30"), says("fine")]
    chat = start(client)
    until(lambda: "assistant" in kinds(entries(client, chat)))
    time.sleep(0.3)  # let the command print
    say(client, chat, "queued")
    stopped = client.post(f"/api/chats/{chat}/stop").json()
    assert [m["text"] for m in stopped["queued"]] == ["queued"]
    found = entries(client, chat)
    assert kinds(found) == [
        "snapshot",
        "user",
        "assistant",
        "tool_result",
        "interrupted",
    ]
    result = found[3]["data"]
    assert result["status"] == "interrupted"
    assert (
        result["content"][0]["text"]
        == "begun\nThe command was stopped before it finished."
    )

    say(client, chat, "go on")
    watch(client, chat)
    sent = model.requests[1].turns
    assert [type(t).__name__ for t in sent] == [
        "UserTurn",
        "ModelTurn",
        "ToolTurn",
        "Notice",
        "UserTurn",
    ]
    assert sent[3] == Notice(context.STOPPED, "interrupted")


def test_stop_during_a_reply_keeps_the_text_so_far(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [[TextDelta(0, "Half an ans"), 30.0]]
    chat = start(client)
    until(lambda: model.requests)
    time.sleep(0.2)
    client.post(f"/api/chats/{chat}/stop")
    found = entries(client, chat)
    assert kinds(found) == ["snapshot", "user", "assistant", "interrupted"]
    assert found[2]["data"]["stop"] == "interrupted"
    assert found[2]["data"]["content"] == [{"type": "text", "text": "Half an ans"}]


def test_a_viewer_who_joins_mid_reply_is_given_what_there_is(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [[TextDelta(0, "Writing "), 0.6, *says("Writing it.")]]
    chat = start(client)
    until(lambda: model.requests)
    time.sleep(0.2)
    events = watch(client, chat)
    page = events[0][1]
    assert page["state"] == "active"
    assert page["reply"] == {
        "attempt": 1,
        "blocks": [{"index": 0, "type": "text", "text": "Writing "}],
    }
    names = [name for name, _ in events]
    assert "entry" in names and names[-1] == "done"
    assert events[-2][0] in ("state", "entry")


def test_a_failed_try_is_shown_and_tried_again(
    client: TestClient, family: Path, model: Scripted, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "RETRY_DELAY", 0)
    model.tries += [[ProviderError("overloaded", "busy", retryable=True)], says("ok")]
    chat = start(client)
    watch(client, chat)
    tries = [e["data"] for e in entries(client, chat) if e["type"] == "assistant"]
    assert [(t["attempt"], t["stop"]) for t in tries] == [(1, "error"), (2, "end_turn")]
    assert tries[0]["error"] == {"code": "overloaded", "message": "busy"}


def test_a_turn_that_cannot_ask_a_model_says_why(
    client: TestClient, family: Path, model: Scripted
) -> None:
    connections.remove("a" * 32)
    chat = start(client)
    watch(client, chat)
    found = entries(client, chat)
    assert kinds(found) == ["user", "assistant"]
    assert "no model connection" in found[1]["data"]["error"]["message"]


def test_a_reply_cut_off_at_the_limit_runs_nothing_and_is_asked_again(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [calls("touch made", stop="max_tokens"), says("shorter")]
    chat = start(client)
    watch(client, chat)
    result = next(
        e["data"] for e in entries(client, chat) if e["type"] == "tool_result"
    )
    assert result["content"][0]["text"] == loop.NOT_RUN and result["status"] == "error"
    assert not (Path.home() / "made").exists()


def test_bash_turned_off_meanwhile_is_not_run(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("hi"), calls("touch made"), says("oh")]
    chat = start(client)
    watch(client, chat)
    settings = config.CONFIGURATION_DIR / "families" / FAMILY / "lead.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"bash": False}))
    say(client, chat, "now make it")
    watch(client, chat)
    result = next(
        e["data"] for e in entries(client, chat) if e["type"] == "tool_result"
    )
    assert result["content"][0]["text"] == "Bash is turned off for this agent."
    assert not (Path.home() / "made").exists()
    told = [t.name for t in model.requests[-1].tools]
    assert told == ["bash", "get_state", "stop"]  # what it was told stays


def test_skills_are_listed_first_and_changes_announced(
    client: TestClient, family: Path, model: Scripted
) -> None:
    skill = family / "skills" / "lead" / "notes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: Writes them.\n---\nHow."
    )
    doc = family_doc()
    doc["agents"]["skills"] = [{"id": "notes"}]
    (family / "family.json").write_text(json.dumps(doc))
    model.tries += [says("one"), says("two")]
    chat = start(client)
    watch(client, chat)
    (family / "family.json").write_text(
        json.dumps(family_doc())
    )  # the skill is taken off
    say(client, chat, "again")
    watch(client, chat)
    found = entries(client, chat)
    assert kinds(found) == [
        "snapshot",
        "family",
        "user",
        "assistant",
        "family_changed",
        "user",
        "assistant",
    ]
    first = found[1]["data"]["content"][0]["text"]
    assert "<name>release-notes</name>" in first and str(skill / "SKILL.md") in first
    assert "Skills removed: notes." in found[4]["data"]["content"][0]["text"]


def test_a_turn_cut_off_by_protean_closing_is_noted_at_the_next(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("hi")]
    chat = start(client)
    watch(client, chat)
    with contextlib.closing(store.open_chat(chats.folder(FAMILY, chat))) as db:
        lost = UserData(content=[TextBlock(text="lost")])  # no reply came
        store.append(db, "root", 2, lost)
    model.tries += [says("sorry")]
    say(client, chat, "still there?")
    watch(client, chat)
    found = entries(client, chat)
    assert kinds(found)[-3:] == ["interrupted", "user", "assistant"]
    assert found[-3]["data"]["content"][0]["text"] == context.CUT_OFF


def test_a_stop_before_anything_ran_leaves_the_chat_idle(
    client: TestClient, family: Path, model: Scripted
) -> None:
    async def go() -> tuple[list[str], str, bool]:
        chat = live.create(FAMILY, "x")
        loop.send(chat, "x")
        returned = await loop.stop(chat)  # the task has not taken its first step
        agent = chat.agent("root")
        return [m.text for m in returned], agent.state, agent.task is None

    assert client.portal
    assert client.portal.call(go) == (["x"], "idle", True)


def test_a_quiet_chat_is_closed_even_after_being_read(
    client: TestClient, family: Path, model: Scripted, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "CHAT_UNLOAD_SECONDS", 0.2)
    model.tries += [says("hi")]
    chat = start(client)
    watch(client, chat)
    entries(client, chat)
    until(lambda: chat not in [c.id for c in live.loaded()])
    assert kinds(entries(client, chat)) == [
        "snapshot",
        "user",
        "assistant",
    ]  # opened again
