"""Sub-agents while chats run: making, resuming and forking them, what comes back to the parent,
background commands, Stop, and what is told of work that did not live to report. The models are
scripted per agent; commands are real."""

import asyncio
import json
from pathlib import Path

import pytest
from chat_fake import (
    Cast,
    entries,
    kinds,
    results,
    say,
    says,
    start,
    until,
    uses,
)
from fastapi.testclient import TestClient

from protean import config
from protean.chat import store
from protean.providers.adapter import ToolTurn, UserTurn
from protean.runtime import context, live, loop, subagents

LEAD, DIG, SCOUT, WRITE = "You lead.", "You dig.", "You scout.", "You write."
PROMPTS = {"lead": LEAD, "digger": DIG, "scout": SCOUT, "writer": WRITE}


def agent(id: str, name: str, *subs: dict, **more) -> dict:
    return {
        "id": id,
        "name": name,
        "description": f"{name} work.",
        "mcps": [],
        "skills": [],
        "sub-agents": list(subs),
        **more,
    }


@pytest.fixture
def crew(family: Path) -> Path:
    """The lead with a digger (which has a scout) and a writer."""
    doc = json.loads((family / "family.json").read_text())
    doc["agents"]["sub-agents"] = [
        agent("digger", "Digger", agent("scout", "Scout")),
        agent("writer", "Writer"),
    ]
    (family / "family.json").write_text(json.dumps(doc))
    for name, prompt in PROMPTS.items():
        (family / "prompts" / f"{name}.md").write_text(prompt)
    return family


@pytest.fixture
def cast(monkeypatch: pytest.MonkeyPatch) -> Cast:
    found = Cast()
    monkeypatch.setattr(loop, "adapter_for", lambda _: found)
    return found


def create(name: str, source: str = "Digger", query: str = "dig", **more) -> tuple:
    return ("create", {"agent_name": name, "from": source, "query": query, **more})


def resume(name: str, query: str, **more) -> tuple:
    return ("resume", {"agent_name": name, "query": query, **more})


def bash(command: str, **more) -> tuple:
    return ("bash", {"command": command, **more})


def settle(client: TestClient, chat: str) -> None:
    """Wait until no agent and no command of the chat is at work."""

    def busy() -> bool:
        found = live.get(chat)
        return found is not None and (
            any(a.task for a in found.agents.values())
            or any(j.running for j in found.jobs.values())
        )

    until(lambda: not portal(client).call(busy))


def portal(client: TestClient):
    """To run something in the app's own loop."""
    assert client.portal
    return client.portal


def told(results_: list[dict]) -> list[str]:
    return [r["content"][0]["text"] for r in results_]


def notes(found: list[dict], kind: str) -> list[str]:
    return [
        e["data"]["content"][0]["text"]
        for e in found
        if e["type"] == "harness" and e["data"]["kind"] == kind
    ]


def row(client: TestClient, chat: str, name: str):
    return portal(client).call(lambda: store.agent(live.load(chat).db, name))


def names(request) -> list[str]:
    return [t.name for t in request.tools]


def texts(request) -> list[str]:
    """What the user's side of a request says."""
    return [
        part
        for turn in request.turns
        if isinstance(turn, UserTurn | ToolTurn)
        for part in turn.content
        if isinstance(part, str)
    ]


def test_a_sub_agent_does_its_part_and_its_reply_is_the_result(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [uses(create("d1", background=False)), says("Done.")]
    cast.tries[DIG] += [says("Found gold.")]
    chat = start(client)
    settle(client, chat)

    [result] = results(client, chat)
    assert (result["status"], result["content"][0]["text"]) == ("ok", "Found gold.")
    assert result["detail"] == {"agent": "d1", "background": False}
    [family] = notes(entries(client, chat), "family")
    assert "<name>Digger</name>" in family and "<name>Writer</name>" in family
    assert context.FINAL_ONLY not in family  # the root serves the person

    [dug] = cast.asked(DIG)
    first, query = texts(dug)
    assert "<name>Scout</name>" in first and context.FINAL_ONLY in first
    assert query == "dig" and len(dug.turns) == 2
    assert names(dug) == ["bash", "create", "get_state", "resume", "stop"]
    assert kinds(entries(client, chat, "d1")) == [
        "snapshot",
        "family",
        "user",
        "assistant",
    ]
    assert row(client, chat, "d1").parent == "root"


def test_a_background_reply_wakes_the_parent(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [uses(create("d1")), says("Waiting."), says("Got it.")]
    cast.tries[DIG] += [[0.3, *says("Gold.")]]
    chat = start(client)
    settle(client, chat)

    assert told(results(client, chat)) == [subagents.CREATED]
    found = entries(client, chat)
    assert kinds(found)[-3:] == ["assistant", "job_done", "assistant"]
    [note] = notes(found, "job_done")
    assert "“d1” has replied:\n\nGold." in note
    assert note in texts(cast.asked(LEAD)[-1])


def test_only_persistent_instances_are_resumed(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1", persistent=False, background=False)),
        uses(resume("d1", "more", background=False)),
        uses(create("d2", background=False)),
        uses(resume("d2", "again", background=False)),
        says("Done."),
    ]
    cast.tries[DIG] += [says("a"), says("b"), says("c")]
    chat = start(client)
    settle(client, chat)

    assert told(results(client, chat)) == [
        "a",
        "“d1” is temporary: it cannot be resumed. Fork it with `create` instead.",
        "b",
        "c",
    ]
    assert texts(cast.asked(DIG)[-1])[1:] == ["dig", "again"]
    assert row(client, chat, "d1").released and not row(client, chat, "d2").released


def test_tools_follow_persistence(client: TestClient, crew: Path, cast: Cast) -> None:
    cast.tries[LEAD] += [
        uses(create("d1", persistent=False, background=False)),
        says("Done."),
    ]
    cast.tries[DIG] += [
        uses(create("s1", "Scout", "look", background=True)),
        uses(bash("true", background=True)),
        says("Looked."),
    ]
    chat = start(client)
    settle(client, chat)

    dug = cast.asked(DIG)[0]
    assert names(dug) == ["bash", "create", "delete", "get_state", "resume"]
    assert not any("background" in t.input_schema["properties"] for t in dug.tools)
    refused = told(results(client, chat, "d1"))
    assert (
        "every agent above you" in refused[0] and "every agent above you" in refused[1]
    )
    assert row(client, chat, "s1") is None


def test_a_fork_starts_from_the_sources_history(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1", persistent=False, background=False)),
        uses(create("d2", "d1", "deeper", background=False)),
        says("Done."),
    ]
    cast.tries[DIG] += [says("Soil."), says("Rock.")]
    chat = start(client)
    settle(client, chat)

    assert told(results(client, chat)) == ["Soil.", "Rock."]
    forked = cast.asked(DIG)[1]
    assert texts(forked)[1:] == ["dig", context.FORKED, "deeper"]
    # a persistent fork of a temporary agent may run things in the background at once
    assert "stop" in names(forked) and "delete" not in names(forked)
    assert kinds(entries(client, chat, "d2")) == [
        "snapshot",
        "family",
        "user",
        "assistant",
        "snapshot",
        "fork",
        "user",
        "assistant",
    ]


def test_the_limits_refuse_what_is_over_them(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    settings = config.CONFIGURATION_DIR / "families" / "me_crew"
    settings.mkdir(parents=True)
    limits = {"maxActiveInstances": 1, "maxBackgroundInstances": 0}
    (settings / "writer.json").write_text(json.dumps(limits))
    write = [create("w1", "Writer", "write"), create("w2", "Writer", "write")]
    cast.tries[LEAD] += [
        uses(write[0]),  # no background allowed: it runs in the foreground
        uses(write[1]),
        uses(("stop", {"name": "w1", "delete": True})),
        uses(write[0]),
        uses(create("w3", "Writer", "write", background=True)),
        says("Done."),
    ]
    cast.tries[WRITE] += [says("Wrote.")]
    chat = start(client)
    settle(client, chat)

    first, full, deleted, taken, background = told(results(client, chat))
    assert first == "Wrote."
    assert full.startswith("“Writer” has as many instances as it may (w1).")
    assert deleted == "Deleted it and all its background jobs and agents."
    assert taken.startswith("There is already an instance called “w1”")
    assert background == "“Writer” may not run in the background: use background=false."


def test_a_background_command_wakes_its_agent_when_it_ends(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(bash("echo out; exit 3", background=True)),
        says("Started."),
        uses(("get_state", {"name": "job-1"})),
        says("It failed."),
    ]
    chat = start(client)
    settle(client, chat)

    started, state = results(client, chat)
    assert started["detail"] == {"job": "job-1", "command": "echo out; exit 3"}
    [note] = notes(entries(client, chat), "job_done")
    assert "job-1 finished with exit code 3" in note and "echo out; exit 3" in note
    log = Path(note.split("Output: ")[1].split("\n")[0])
    assert log.read_text() == "out\n"
    assert state["content"][0]["text"].startswith("job-1: exited with code 3.")
    assert "Last lines:\nout" in state["content"][0]["text"]


def test_a_stopped_command_wakes_nothing(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(bash("sleep 30", background=True)),
        uses(("stop", {"name": "job-1"})),
        says("Stopped."),
    ]
    chat = start(client)
    settle(client, chat)
    assert told(results(client, chat))[1] == "Stopped job-1."
    assert not notes(entries(client, chat), "job_done")


def test_a_log_keeps_the_newest_of_a_flood(
    client: TestClient, crew: Path, cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "JOB_LOG_LIMIT", 1000)
    flood = "for i in $(seq 1 3000); do echo line-$i; done"
    cast.tries[LEAD] += [uses(bash(flood, background=True)), says("ok"), says("ok")]
    chat = start(client)
    settle(client, chat)
    log = portal(client).call(lambda: live.load(chat).folder / "jobs" / "job-1.log")
    kept = log.read_text()
    assert kept.startswith("[Earlier output left out]\n") and len(kept) <= 1100
    assert kept.endswith("line-2999\nline-3000\n")


def test_stopping_an_instance_stops_what_is_under_it(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1")),
        uses(bash("sleep 1")),  # time for d1 to start its command
        uses(("stop", {"name": "d1"})),
        says("Stopped."),
    ]
    cast.tries[DIG] += [uses(bash("sleep 30")), says("never")]
    chat = start(client)
    settle(client, chat)

    assert told(results(client, chat))[2] == "Stopped it, with everything under it."
    [stopped] = results(client, chat, "d1")
    assert stopped["status"] == "interrupted"
    dug = entries(client, chat, "d1")
    assert notes(dug, "interrupted") == [context.PARENT_STOPPED]
    assert not notes(entries(client, chat), "job_done")
    assert not row(client, chat, "d1").released


def test_a_temporary_agent_deletes_its_own(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1", persistent=False, background=False)),
        says("Done."),
    ]
    cast.tries[DIG] += [
        uses(create("s1", "Scout", "look", background=False)),
        uses(("delete", {"name": "s1"})),
        uses(resume("s1", "x", background=False)),
        says("Cleaned."),
    ]
    cast.tries[SCOUT] += [says("Seen.")]
    chat = start(client)
    settle(client, chat)

    assert told(results(client, chat, "d1")) == [
        "Seen.",
        "Deleted it and all its background jobs and agents.",
        "“s1” was deleted. Fork it with `create` instead.",
    ]
    assert row(client, chat, "s1").released


def test_the_stop_button_stops_the_family(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1"), create("w1", "Writer", "write", persistent=False)),
        says("Waiting."),
        says("Understood."),
    ]
    cast.tries[DIG] += [uses(bash("sleep 30"))]
    cast.tries[WRITE] += [uses(bash("sleep 30"))]
    chat = start(client)

    def working() -> bool:
        found = live.load(chat)
        return (
            all((a := found.agents.get(n)) and a.tools for n in ("d1", "w1"))
            and not found.agents["root"].task
        )

    until(lambda: portal(client).call(working))
    assert client.post(f"/api/chats/{chat}/stop").status_code == 200
    settle(client, chat)

    assert notes(entries(client, chat), "job_done") == [
        "<job_done>\nSub-agent “d1” was stopped with the chat.\n</job_done>",
        "<job_done>\nSub-agent “w1” was stopped with the chat.\n</job_done>",
    ]
    assert notes(entries(client, chat, "d1"), "interrupted") == [context.STOPPED]
    assert row(client, chat, "w1").released and not row(client, chat, "d1").released
    say(client, chat, "go on?")
    settle(client, chat)
    assert "go on?" == texts(cast.asked(LEAD)[-1])[-1]


def test_what_did_not_live_to_report_is_told_at_the_next_turn(
    client: TestClient, crew: Path, cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1"), bash("sleep 30", background=True)),
        says("Waiting."),
        says("I see."),
    ]
    cast.tries[DIG] += [[30, *says("never")]]
    chat = start(client)
    until(lambda: len(cast.asked(LEAD)) == 2 and len(cast.asked(DIG)) == 1)
    until(lambda: portal(client).call(lambda: not live.load(chat).agents["root"].task))

    async def crash() -> None:
        """Protean dies: nothing more is written."""
        found = live._chats.pop(chat)
        monkeypatch.setattr(found, "record", lambda *_: None)
        for job in found.jobs.values():
            job.stopped = True
        running = [a.task for a in found.agents.values()]
        running += [j.task for j in found.jobs.values()]
        tasks = [t for t in running if t and not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        found.db.close()

    portal(client).call(crash)
    say(client, chat, "still there?")
    settle(client, chat)

    lost = notes(entries(client, chat), "job_done")
    assert any("“d1” was cut off when Protean closed. Resume it" in n for n in lost)
    assert any("job-1 was cut off when Protean closed." in n for n in lost)


def test_two_waiting_calls_get_two_turns(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1", background=False), resume("d1", "more", background=False)),
        says("Done."),
    ]
    cast.tries[DIG] += [says("one"), says("two")]
    chat = start(client)
    settle(client, chat)

    assert told(results(client, chat)) == ["one", "two"]
    found = entries(client, chat, "d1")
    assert [e["turn"] for e in found if e["type"] == "user"] == [1, 2]


def test_a_busy_instance_reads_a_message_at_its_next_step(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1")),
        uses(resume("d1", "also this")),
        says("Waiting."),
        says("Got both."),
    ]
    cast.tries[DIG] += [uses(bash("sleep 0.5")), says("both done")]
    chat = start(client)
    settle(client, chat)

    assert told(results(client, chat))[1] in (subagents.DELIVERED, subagents.QUEUED)
    second = cast.asked(DIG)[1]
    assert texts(second)[-1] == "also this"
    [note] = notes(entries(client, chat), "job_done")
    assert "both done" in note


def test_get_state_says_what_each_is_doing(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1"), create("w1", "Writer", "write", background=False)),
        uses(("get_state", {})),
        uses(("get_state", {"name": "w1"})),
        says("Done."),
        says("Noted."),
    ]
    cast.tries[DIG] += [[1, *says("late")]]
    cast.tries[WRITE] += [says("Draft.")]
    chat = start(client)
    settle(client, chat)

    every, one = told(results(client, chat))[2:]
    assert "Background instances:\n- d1 (Digger): active" in every
    assert "Foreground instances:\n- w1 (Writer): idle" in every
    assert one.startswith("w1: an instance of Writer, persistent. State: idle.")
    assert one.endswith("Its latest text:\nDraft.")


def test_hooks_hear_of_the_family(client: TestClient, crew: Path, cast: Cast) -> None:
    doc = json.loads((crew / "family.json").read_text())
    log = "cat >> events.jsonl; echo >> events.jsonl"

    def hook(event: str) -> dict:
        return {
            "id": event.lower(),
            "event": event,
            "action": log,
            "cwd": "log",
            "wait": True,
        }

    doc["agents"]["hooks"] = [hook("preToolUse")]
    doc["agents"]["sub-agents"][0]["hooks"] = [hook("agentStart"), hook("agentEnd")]
    (crew / "family.json").write_text(json.dumps(doc))
    for name in ("lead", "digger"):
        (crew / "hooks" / name / "log").mkdir(parents=True)
    cast.tries[LEAD] += [
        uses(create("d1", persistent=False, background=False)),
        says("Done."),
    ]
    cast.tries[DIG] += [says("x")]
    chat = start(client)
    settle(client, chat)

    def logged(name: str) -> list[dict]:
        path = crew / "hooks" / name / "log" / "events.jsonl"
        lines = path.read_text().splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    until(lambda: (crew / "hooks" / "digger" / "log" / "events.jsonl").exists())
    until(lambda: len(logged("digger")) == 2)
    [used] = logged("lead")
    assert used["tool"] == {"source": "family", "name": "create", "mcpId": None}
    started, ended = logged("digger")
    assert (started["event"], started["resumed"]) == ("agentStart", False)
    assert (ended["event"], ended["reason"]) == ("agentEnd", "released")
    assert ended["agentId"] == "digger" and ended["instance"] == "d1"


def test_a_stopped_instance_hears_what_was_stopped_under_it(
    client: TestClient, crew: Path, cast: Cast
) -> None:
    cast.tries[LEAD] += [
        uses(create("d1")),
        uses(bash("sleep 1")),
        uses(("stop", {"name": "d1"})),
        says("Stopped."),
    ]
    cast.tries[DIG] += [uses(create("s1", "Scout", "look")), says("Waiting on s1.")]
    cast.tries[SCOUT] += [uses(bash("sleep 30"))]
    chat = start(client)
    settle(client, chat)

    assert notes(entries(client, chat, "d1"), "job_done") == [
        "<job_done>\nSub-agent “s1” was stopped.\n</job_done>"
    ]
    [replied] = notes(entries(client, chat), "job_done")  # d1's reply, before the stop
    assert "Waiting on s1." in replied and "is still running" in replied
