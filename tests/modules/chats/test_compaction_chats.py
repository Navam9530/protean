"""Compaction while chats run: at the threshold, on request, after a request that was too large,
"Apply latest", and what happens when the summary does not come. The model is scripted."""

import json
from pathlib import Path

import pytest
from chat_fake import (
    FAMILY,
    Cast,
    calls,
    entries,
    kinds,
    say,
    says,
    start,
    until,
    uses,
    watch,
)
from fastapi.testclient import TestClient
from provider_fake import Scripted

from protean import config
from protean.chat.schemas import CompactStartData, TextBlock, UserData
from protean.family.hook_events import EVENTS
from protean.providers.adapter import ProviderError, UserTurn
from protean.runtime import compaction, live, loop


def small_window(tokens: int = 4000) -> None:
    """A model the catalogue does not list, so its window can be set."""
    path = config.CONFIGURATION_DIR / "families" / FAMILY / "lead.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"model": "tiny", "contextWindow": tokens}))


def compact(client: TestClient, chat: str, agent: str = "root") -> int:
    return client.post(f"/api/chats/{chat}/agents/{agent}/compact").status_code


def portal(client: TestClient):
    """To run something in the app's own loop."""
    assert client.portal
    return client.portal


def settle(client: TestClient, chat: str) -> None:
    def busy() -> bool:
        found = live.get(chat)
        return found is not None and any(a.task for a in found.agents.values())

    until(lambda: not portal(client).call(busy))


def last(found: list[dict], type: str) -> dict:
    return [e for e in found if e["type"] == type][-1]["data"]


def page(client: TestClient, chat: str) -> dict:
    return watch(client, chat)[0][1]


def text_of(request) -> list[str]:
    return [p for t in request.turns for p in getattr(t, "content", []) if p]


def test_the_history_is_compacted_at_the_threshold(
    client: TestClient, family: Path, model: Scripted
) -> None:
    small_window()  # compacts at 2,000 tokens
    model.tries += [says("first"), says("what was done"), says("second")]
    chat = start(client, "a" * 3000)
    settle(client, chat)
    say(client, chat, "b" * 5000)
    settle(client, chat)

    found = entries(client, chat)
    assert kinds(found) == [
        "snapshot",
        "user",
        "assistant",
        "compact_start",
        "user",
        "assistant",
        "compact_end",
        "user",
        "assistant",
    ]
    assert found[3]["data"] == {"reason": "threshold"}
    assert last(found, "compact_end") == {"text": "what was done"}  # nothing kept
    asked = model.requests[1].turns[-1]
    assert asked == UserTurn([config.BUILTIN_SUMMARY_PROMPT])
    assert model.requests[2].turns == [
        UserTurn(["<summary>\nwhat was done\n</summary>"]),
        UserTurn(["b" * 5000]),
    ]


def test_compact_now_on_an_idle_agent_waits_for_its_next_turn(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one"), says("two")]
    chat = start(client, "first")
    settle(client, chat)
    say(client, chat, "second")
    settle(client, chat)

    assert compact(client, chat) == 204
    assert compact(client, chat) == 204  # asking again changes nothing
    found = entries(client, chat)
    assert found[-1]["type"] == "compact_start"
    assert page(client, chat)["asked"] is True
    assert len(model.requests) == 2

    model.tries += [says("the summary"), says("three")]
    say(client, chat, "third")
    settle(client, chat)
    found = entries(client, chat)
    end = last(found, "compact_end")
    second = next(e for e in found if e["type"] == "user" and e["turn"] == 2)
    assert end == {"text": "the summary", "keepFrom": second["seq"]}
    said = text_of(model.requests[-1])
    assert said[0] == "<summary>\nthe summary\n</summary>"
    assert "second" in said and "third" in said and "first" not in said
    assert page(client, chat)["asked"] is False


def test_compact_now_during_a_turn_is_done_at_the_next_step(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [[0.5, *calls("echo hi")], says("so far"), says("done")]
    chat = start(client)
    until(lambda: model.requests)
    assert compact(client, chat) == 204
    settle(client, chat)

    found = entries(client, chat)
    assert kinds(found) == [
        "snapshot",
        "user",
        "assistant",
        "tool_result",
        "compact_start",
        "user",
        "assistant",
        "compact_end",
        "assistant",
    ]
    assert found[4]["data"] == {"reason": "manual"}
    assert text_of(model.requests[-1]) == ["<summary>\nso far\n</summary>"]


def test_a_model_that_calls_tools_instead_of_summarizing_loses_the_oldest(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one"), says("two")]
    chat = start(client, "first")
    settle(client, chat)
    say(client, chat, "second")
    settle(client, chat)
    compact(client, chat)
    model.tries += [calls("touch made"), calls("touch made"), says("three")]
    say(client, chat, "third")
    settle(client, chat)

    assert last(entries(client, chat), "compact_end")["text"] == compaction.CUT
    assert not (Path.home() / "made").exists()  # its calls are not run
    said = text_of(model.requests[-1])
    assert said[0] == f"<summary>\n{compaction.CUT}\n</summary>"
    assert "first" not in said


def test_a_provider_that_fails_leaves_the_history_as_it_was(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)
    compact(client, chat)
    model.tries += [[ProviderError("auth", "That key is not accepted.")], says("two")]
    say(client, chat, "second")
    settle(client, chat)

    found = entries(client, chat)
    assert last(found, "compact_end") == {}
    assert text_of(model.requests[-1]) == ["first", "second"]


def test_a_request_too_large_is_compacted_and_sent_again(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)
    model.tries += [
        [ProviderError("context_overflow", "Too long.")],
        says("short now"),
        says("two"),
    ]
    say(client, chat, "second")
    settle(client, chat)

    found = entries(client, chat)
    assert kinds(found)[-6:] == [
        "assistant",  # the request that was too large
        "compact_start",
        "user",
        "assistant",
        "compact_end",
        "assistant",
    ]
    assert found[-5]["data"] == {"reason": "overflow"}
    assert found[-1]["data"]["content"][0]["text"] == "two"


def test_a_history_too_large_for_the_summary_is_sent_as_text(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)
    compact(client, chat)
    model.tries += [
        [ProviderError("context_overflow", "Too long.")],
        says("from the text"),
        says("two"),
    ]
    say(client, chat, "second")
    settle(client, chat)

    as_text = model.requests[-2]
    assert as_text.tools == [] and as_text.system == "You lead."
    [asked] = text_of(as_text)
    assert "<conversation>\n[User]: first\n\n[Assistant]: one\n</conversation>" in asked
    assert asked.endswith(config.BUILTIN_SUMMARY_PROMPT)
    assert last(entries(client, chat), "compact_end")["text"] == "from the text"


def test_apply_latest_takes_the_new_prompt_after_compacting(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)
    assert page(client, chat)["apply"] is False

    (family / "prompts" / "lead.md").write_text("You lead well.")
    assert page(client, chat)["apply"] is True
    compact(client, chat)
    model.tries += [says("summed"), says("two")]
    say(client, chat, "second")
    settle(client, chat)

    assert model.requests[-2].system == "You lead."  # the summary reads the cache
    assert model.requests[-1].system == "You lead well."
    assert kinds(entries(client, chat))[-4:] == [
        "compact_end",
        "snapshot",
        "user",
        "assistant",
    ]
    assert page(client, chat)["apply"] is False


def test_stop_during_a_compaction_changes_nothing(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)
    compact(client, chat)
    model.tries += [[5, *says("never")], says("two")]
    say(client, chat, "second")
    until(lambda: len(model.requests) == 2)
    stopped = client.post(f"/api/chats/{chat}/stop").json()
    assert [m["text"] for m in stopped["queued"]] == ["second"]
    assert last(entries(client, chat), "compact_end") == {}

    say(client, chat, "again")
    settle(client, chat)
    assert text_of(model.requests[-1]) == ["first", "again"]


def test_a_compaction_cut_off_is_closed_at_the_next_turn(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)

    def cut_off() -> None:  # as Protean closing in the middle of one leaves it
        found = live.load(chat)
        agent = found.agent("root")
        found.record(agent, 2, CompactStartData(reason="threshold"))
        found.record(agent, 2, UserData(content=[TextBlock(text="summarize")]))

    portal(client).call(cut_off)
    model.tries += [says("two")]
    say(client, chat, "second")
    settle(client, chat)
    assert last(entries(client, chat), "compact_end") == {}
    assert text_of(model.requests[-1]) == ["first", "second"]


def test_a_note_written_while_one_waits_is_still_sent(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [uses(("bash", {"command": "sleep 30", "background": True}))]
    model.tries += [says("started")]
    chat = start(client, "first")
    settle(client, chat)
    compact(client, chat)
    client.post(f"/api/chats/{chat}/stop")  # the command is stopped: a note is written
    model.tries += [[ProviderError("auth", "No.")], says("two")]
    say(client, chat, "second")
    settle(client, chat)
    assert any("job-1 was stopped" in part for part in text_of(model.requests[-1]))


def test_what_the_agent_has_and_runs_is_said_again(
    client: TestClient, family: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = json.loads((family / "family.json").read_text())
    doc["agents"]["sub-agents"] = [
        {"id": "digger", "name": "Digger", "description": "Digs.", "sub-agents": []}
    ]
    (family / "family.json").write_text(json.dumps(doc))
    (family / "prompts" / "digger.md").write_text("You dig.")
    cast = Cast()
    monkeypatch.setattr(loop, "adapter_for", lambda _: cast)
    create = ("create", {"agent_name": "d1", "from": "Digger", "query": "dig"})
    cast.tries["You lead."] += [uses(create), says("waiting"), says("summed")]
    cast.tries["You lead."] += [says("ok"), says("heard")]
    cast.tries["You dig."] += [[3, *says("gold")]]
    chat = start(client, "first")
    until(lambda: len(cast.asked("You lead.")) == 2)
    until(lambda: not portal(client).call(lambda: live.load(chat).agent("root").task))
    compact(client, chat)
    say(client, chat, "second")
    until(lambda: len(cast.asked("You lead.")) == 4)

    after = text_of(cast.asked("You lead.")[3])
    assert after[0].startswith("<family>") and "<name>Digger</name>" in after[0]
    assert after[1] == "<summary>\nsummed\n</summary>"
    assert "<running>\n- Sub-agent d1 (Digger): active\n</running>" in after
    client.post(f"/api/chats/{chat}/stop")


def test_only_an_agent_with_a_history_that_still_runs_is_compacted(
    client: TestClient, family: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = json.loads((family / "family.json").read_text())
    doc["agents"]["sub-agents"] = [
        {"id": "digger", "name": "Digger", "description": "Digs.", "sub-agents": []}
    ]
    (family / "family.json").write_text(json.dumps(doc))
    cast = Cast()
    monkeypatch.setattr(loop, "adapter_for", lambda _: cast)
    settings = config.CONFIGURATION_DIR / "families" / FAMILY / "lead.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("not json")
    chat = start(client)
    settle(client, chat)
    assert compact(client, chat) == 409  # its first turn never got going
    assert compact(client, chat, "nobody") == 404

    settings.unlink()
    args = {"agent_name": "d1", "from": "Digger", "query": "dig"}
    create = ("create", {**args, "persistent": False, "background": False})
    cast.tries["You lead."] += [uses(create), says("done")]
    cast.tries[""] += [says("gold")]  # the digger has no prompt file
    say(client, chat, "go")
    settle(client, chat)
    assert compact(client, chat, "d1") == 409  # released: it never runs again


def test_hooks_hear_of_a_compaction(
    client: TestClient, family: Path, model: Scripted
) -> None:
    doc = json.loads((family / "family.json").read_text())
    log = "cat >> events.jsonl; echo >> events.jsonl"
    doc["agents"]["hooks"] = [
        {"id": e.lower(), "event": e, "action": log, "cwd": "log", "wait": True}
        for e in ("preCompact", "postCompact")
    ]
    (family / "family.json").write_text(json.dumps(doc))
    folder = family / "hooks" / "lead" / "log"
    folder.mkdir(parents=True)
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)
    compact(client, chat)
    model.tries += [says("summed"), says("two")]
    say(client, chat, "second")
    settle(client, chat)

    told = [
        json.loads(line)
        for line in (folder / "events.jsonl").read_text().splitlines()
        if line.strip()
    ]
    for event in told:
        EVENTS[event["event"]].model_validate(event)
    before, after = told
    assert (before["event"], before["reason"]) == ("preCompact", "manual")
    assert (after["event"], after["success"]) == ("postCompact", True)
    assert before["turnId"] == after["turnId"] == "root-2"
    assert before["tokensBefore"] > 0 and after["tokensAfter"] > 0


def test_nothing_is_compacted_when_the_fixed_part_is_already_too_large(
    client: TestClient, family: Path, model: Scripted
) -> None:
    small_window(100)  # the tools alone are larger
    model.tries += [says("one"), says("two")]
    chat = start(client, "first")
    settle(client, chat)
    say(client, chat, "second")
    settle(client, chat)
    assert "compact_start" not in kinds(entries(client, chat))


def test_asking_again_after_a_cut_off_one_closes_it_first(
    client: TestClient, family: Path, model: Scripted
) -> None:
    model.tries += [says("one")]
    chat = start(client, "first")
    settle(client, chat)

    def leave() -> None:  # a threshold compaction Protean closed in the middle of
        found = live.load(chat)
        found.record(found.agent("root"), 1, CompactStartData(reason="threshold"))

    portal(client).call(leave)
    assert compact(client, chat) == 204
    found = entries(client, chat)
    assert [e["type"] for e in found[-3:]] == [
        "compact_start",
        "compact_end",
        "compact_start",
    ]

    def dropped() -> None:  # Stop writes a parent's message it did not deliver
        found = live.load(chat)
        content = [TextBlock(text="go on")]
        data = UserData(content=content, background=True)
        found.record(found.agent("root"), 1, data)

    portal(client).call(dropped)
    assert page(client, chat)["asked"] is True
