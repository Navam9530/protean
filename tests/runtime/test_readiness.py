"""The readiness stage of a save, through the real stream: real servers are started, real hook
commands are read, and the person is told about every problem at once, each in its place."""

import asyncio
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest
from helpers import alive, family, free_port, good_files, make_import, parse_events

from protean import config
from protean.core import profile
from protean.family.schemas import read_family
from protean.modules.families import save as saving
from protean.runtime import processes, readiness

NAME = "me_code-crew"
DRAFT = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
LEGACY_FILE = Path(__file__).parent / "servers" / "legacy.py"
LEGACY = LEGACY_FILE.read_text()


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture(autouse=True)
def nothing_is_left_running():
    yield
    assert not processes._live


def stdio(server_id: str = "srv", **fields) -> dict:
    return {
        "id": server_id,
        "managedBy": "harness",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["server.py"],
        "cwd": server_id,
        **fields,
    }


def http(port: int, server_id: str = "web", **fields) -> dict:
    return stdio(
        server_id,
        transport="http",
        args=["server.py", "--port", str(port)],
        port=port,
        **fields,
    )


def hook(hook_id: str, action: str, **fields) -> dict:
    return {"id": hook_id, "event": "turnEnd", "action": action, **fields}


def make_draft(
    client,
    home,
    *,
    lead=(),
    reviewer=(),
    hooks=(),
    reviewer_hooks=(),
    code: dict[str, str] | None = None,
    secrets: dict | None = None,
) -> None:
    """A draft whose lead and reviewer have the given MCP servers (each harness server's code is
    the legacy fixture, unless `code` has its own, by server id) and hooks."""
    fam = family()
    fam["agents"]["mcps"] = list(lead)
    fam["agents"]["hooks"] = list(hooks)
    fam["agents"]["sub-agents"][0]["mcps"] = list(reviewer)
    fam["agents"]["sub-agents"][0]["hooks"] = list(reviewer_hooks)
    files: dict[str, str | bytes] = {"family.json": json.dumps(fam)}
    for agent, servers in (("lead", lead), ("reviewer", reviewer)):
        for server in servers:
            if server["managedBy"] == "harness" and server.get("cwd"):
                text = (code or {}).get(server["id"], LEGACY)
                files[f"mcps/{agent}/{server['cwd']}/server.py"] = text
    for agent, found in (("lead", hooks), ("reviewer", reviewer_hooks)):
        for each in found:
            if each.get("cwd"):
                files[f"hooks/{agent}/{each['cwd']}/run.py"] = "print('hi')\n"
    make_import(home, good_files(**files))
    r = client.post(
        "/api/drafts",
        json={
            "kind": "import",
            "importId": "a" * 32,
            "owner": "me",
            "repo": "code-crew",
        },
    )
    assert r.status_code == 201, r.text
    if secrets:
        doc = client.get(SHOWN).json()
        doc["secrets"] = secrets
        assert client.put(DRAFT, json=doc).status_code == 200


def save(client) -> list[tuple[str, dict]]:
    r = client.post(f"{DRAFT}/save", json={})
    assert r.status_code == 200, r.text
    return parse_events(r.text)


def ready(events, kind: str | None = None) -> list[dict]:
    return [
        d for e, d in events if e == "ready" and (kind is None or d["kind"] == kind)
    ]


def final(events, item: str) -> dict:
    return next(d for d in ready(events) if d["id"] == item and d["state"] != "running")


def error(events) -> dict:
    assert events[-1][0] == "error", events[-3:]
    return events[-1][1]


def saved(home) -> bool:
    return (home / "families" / NAME / "family.json").is_file()


# ---- everything passes -----------------------------------------------------------------------------


def test_servers_and_hooks_that_work_are_checked_and_the_family_is_saved(
    client, home
) -> None:
    make_draft(
        client,
        home,
        lead=[stdio("files"), http(free_port(), "web")],
        reviewer=[stdio("notes")],
        hooks=[hook("fmt", "python3 run.py", cwd="fmt"), hook("log", "date -u")],
    )
    events = save(client)
    assert events[-1][0] == "done" and saved(home)
    stage_ids = [d["id"] for e, d in events if e == "stage" and d["state"] == "running"]
    assert stage_ids == [
        "schema",
        "agents",
        "keys",
        "configuration",
        "readiness",
        "tools",
        "workspace",
        "promote",
    ]
    assert (
        "stage",
        {"id": "readiness", "state": "done", "note": "3 servers, 2 hooks"},
    ) in events
    # in the order of the tree, then the hooks; each server runs and then reports
    finished = [
        (d["kind"], d.get("agentId"), d["id"])
        for d in ready(events)
        if d["state"] == "ok"
    ]
    assert sorted(finished[:3]) == [
        ("mcp", "lead", "files"),
        ("mcp", "lead", "web"),
        ("mcp", "reviewer", "notes"),
    ]
    assert finished[3:] == [("hook", "lead", "fmt"), ("hook", "lead", "log")]
    assert (
        "legacy 2025-06-18 · legacy 1.0 · 2 tools" in final(events, "files")["detail"]
    )


def test_each_server_reports_what_is_being_started_before_it_answers(
    client, home
) -> None:
    make_draft(client, home, lead=[stdio("files")])
    started = [d for d in ready(save(client)) if d["state"] == "running"]
    assert started == [
        {
            "kind": "mcp",
            "agentId": "lead",
            "id": "files",
            "state": "running",
            "detail": f"{sys.executable} server.py",
        }
    ]


def test_a_family_with_no_servers_and_no_hooks_has_nothing_to_check(
    client, home
) -> None:
    make_draft(client, home)
    events = save(client)
    assert (
        "stage",
        {"id": "readiness", "state": "done", "note": "nothing to check"},
    ) in events
    assert ready(events) == []


def test_the_values_a_server_is_given_reach_it(client, home) -> None:
    server = stdio("files", serverEnv=["TOOLS"])
    secrets = {"mcps": {"lead": {"files": {"serverEnv": {"TOOLS": "one,two,three"}}}}}
    make_draft(client, home, lead=[server], secrets=secrets)
    events = save(client)
    assert "3 tools" in final(events, "files")["detail"]


# ---- what does not pass is reported, all of it, and nothing is saved --------------------------------


def test_every_problem_is_reported_at_once_each_pinned_to_its_place(
    client, home
) -> None:
    broken = "import sys; print('no module named yaml', file=sys.stderr); sys.exit(1)"
    make_draft(
        client,
        home,
        lead=[stdio("files", command="no-such-program-xyz")],
        reviewer=[stdio("notes")],
        hooks=[
            hook("ok", "date -u"),
            hook("bad", "no-such-tool --x"),
            hook("syntax", "if [ -f x ]; then"),
        ],
        code={"notes": broken},
    )
    events = save(client)
    failure = error(events)
    assert failure["code"] == "not_ready"
    assert failure["message"] == (
        "4 of 5 servers and hook commands did not pass. Nothing was saved: fix them and save again."
    )
    found = {
        (i["kind"], i.get("agentId"), i["itemId"], i["field"])
        for i in failure["issues"]
    }
    assert found == {
        ("mcp", "lead", "files", "command"),
        ("mcp", "reviewer", "notes", "command"),
        ("hook", "lead", "bad", "action"),
        ("hook", "lead", "syntax", "action"),
    }
    by_item = {i["itemId"]: i["message"] for i in failure["issues"]}
    assert by_item["files"] == "`no-such-program-xyz` was not found on PATH."
    assert by_item["bad"] == "`no-such-tool` was not found on PATH."
    assert (
        "no module named yaml" in by_item["notes"]
        and "stopped before it answered" in by_item["notes"]
    )
    assert ("stage", {"id": "readiness", "state": "error"}) in events
    assert not saved(home) and (home / "drafts" / NAME / "family.json").is_file()


def test_a_working_server_is_not_blamed_for_the_others(client, home) -> None:
    make_draft(
        client, home, lead=[stdio("good"), stdio("bad", command="no-such-program-xyz")]
    )
    events = save(client)
    assert (
        final(events, "good")["state"] == "ok"
        and final(events, "bad")["state"] == "error"
    )
    assert [i["itemId"] for i in error(events)["issues"]] == ["bad"]


def test_a_value_never_shows_in_a_message(client, home) -> None:
    secret = "s3cr3t-token-value"
    code = (
        f"import sys; print('connecting with {secret}', file=sys.stderr); sys.exit(1)"
    )
    server = stdio("files", serverEnv=["API_TOKEN"])
    secrets = {"mcps": {"lead": {"files": {"serverEnv": {"API_TOKEN": secret}}}}}
    make_draft(client, home, lead=[server], secrets=secrets, code={"files": code})
    events = save(client)
    assert (
        secret not in json.dumps(events)
        and "connecting with •••" in error(events)["issues"][0]["message"]
    )


def where_it_ran(tmp_path: Path) -> tuple[str, str]:
    """A stdio server that writes the folder it runs in to a file, and the file."""
    mark = tmp_path / "ran-in"
    code = (
        "import os, runpy\n"
        f"open({str(mark)!r}, 'w').write(os.getcwd())\n"
        f"runpy.run_path({str(LEGACY_FILE)!r}, run_name='__main__')\n"
    )
    return code, str(mark)


def test_a_server_with_no_folder_runs_in_the_family_folder(
    client, home, tmp_path
) -> None:
    code, mark = where_it_ran(tmp_path)
    server = {**stdio("here", args=["-c", code]), "cwd": None}
    del server["cwd"]
    make_draft(client, home, lead=[server])
    assert save(client)[-1][0] == "done"
    assert Path(mark).read_text() == str((home / "drafts" / NAME).resolve())


def test_a_server_with_a_folder_runs_in_it(client, home, tmp_path) -> None:
    code, mark = where_it_ran(tmp_path)
    make_draft(client, home, lead=[stdio("here", args=["-c", code], cwd="srv")])
    # the folder must exist for the family to be valid: upload it as the UI does
    parts = [("files", ("srv/server.py", b"x"))]
    assert client.put(f"{DRAFT}/agents/lead/mcps/srv", files=parts).status_code == 200
    assert save(client)[-1][0] == "done"
    assert Path(mark).read_text() == str(
        (home / "drafts" / NAME / "mcps" / "lead" / "srv").resolve()
    )


def test_a_value_with_a_nul_character_cannot_be_handed_to_a_program(
    client, home
) -> None:
    server = stdio("files", serverEnv=["API_TOKEN"])
    secrets = {"mcps": {"lead": {"files": {"serverEnv": {"API_TOKEN": "ab\u0000cd"}}}}}
    make_draft(client, home, lead=[server], secrets=secrets)
    issue = error(save(client))["issues"][0]
    assert (issue["itemId"], issue["field"]) == ("files", "serverEnv")
    assert issue["message"] == "The value of API_TOKEN contains a NUL character."


def test_a_hook_command_is_read_and_never_run(client, home) -> None:
    marker = home / "ran"
    make_draft(client, home, hooks=[hook("h", f"touch {marker}")])
    assert save(client)[-1][0] == "done"
    assert not marker.exists()


# ---- the tool names ---------------------------------------------------------------------------------


def test_a_disabled_tool_the_server_does_not_have_is_a_warning_and_does_not_block(
    client, home
) -> None:
    make_draft(client, home, lead=[stdio("files", disabledTools=["delete_everything"])])
    events = save(client)
    assert events[-1][0] == "done"
    warning = "The server has no tool called “delete_everything”, so disabling it does nothing."
    assert (
        final(events, "files")["state"] == "warning"
        and final(events, "files")["message"] == warning
    )
    assert (
        "warning",
        {"message": f"MCP server “files” of “lead”: {warning}"},
    ) in events
    assert (
        "stage",
        {"id": "readiness", "state": "warning", "note": "1 server, 0 hooks"},
    ) in events


def test_two_tools_that_would_end_up_with_one_name_block_the_save(client, home) -> None:
    make_draft(client, home, lead=[stdio("files", toolAliases={"alpha": "beta"})])
    failure = error(save(client))
    assert failure["code"] == "not_ready"
    assert [(i["field"], i["severity"]) for i in failure["issues"]] == [
        ("toolAliases", "error")
    ]


def test_a_server_with_no_port_is_given_one_and_checked(client, home) -> None:
    make_draft(client, home, lead=[stdio("web", transport="http", args=["server.py"])])
    events = save(client)
    assert final(events, "web")["state"] == "ok" and saved(home)


# ---- servers that cannot both run ----------------------------------------------------------------------


def test_two_servers_of_one_family_on_one_port_are_reported_and_only_one_is_started(
    client, home
) -> None:
    port = free_port()
    make_draft(
        client, home, lead=[http(port, "first")], reviewer=[http(port, "second")]
    )
    events = save(client)
    failure = error(events)
    assert [(i["itemId"], i["field"]) for i in failure["issues"]] == [
        ("second", "port")
    ]
    assert failure["issues"][0]["message"] == (
        f"Port {port} is also used by “first” of “lead”: two servers cannot both listen on it."
    )
    assert final(events, "first")["state"] == "ok"


def test_servers_are_checked_a_few_at_a_time(
    client, home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "LOCAL_PROBES_AT_ONCE", 1)
    make_draft(client, home, lead=[stdio("one"), stdio("two")])
    states = [(d["id"], d["state"]) for d in ready(save(client))]
    assert states == [
        ("one", "running"),
        ("one", "ok"),
        ("two", "running"),
        ("two", "ok"),
    ]


# ---- a second save, an edit meanwhile, a closed stream, a machine that cannot ----------------------------


def test_a_draft_that_is_already_being_saved_is_refused(client, home) -> None:
    make_draft(client, home, lead=[stdio("files")])
    saving._saving.add(NAME)
    try:
        failure = error(save(client))
    finally:
        saving._saving.discard(NAME)
    assert failure["code"] == "busy"
    assert not saved(home)
    assert save(client)[-1][0] == "done"  # and once it is over, the draft can be saved


def test_a_draft_edited_while_it_is_checked_must_be_saved_again(client, home) -> None:
    touch = (  # a server that edits the draft's family.json, as an editor open in another tab would
        "import pathlib\n"
        "f = pathlib.Path('../../../family.json')\n"
        "f.write_text(f.read_text() + ' ')\n"
        f"exec(compile({LEGACY!r}, 'server.py', 'exec'))\n"
    )
    make_draft(client, home, lead=[stdio("files")], code={"files": touch})
    failure = error(save(client))
    assert (
        failure["code"] == "conflict"
        and "edited while it was being checked" in failure["message"]
    )
    assert not saved(home)


def test_closing_the_stream_stops_the_servers_it_started(
    client, home, tmp_path: Path
) -> None:
    pidfile = tmp_path / "pid"
    port = free_port()
    slow = http(port, "slow", serverEnv=["START_DELAY", "PIDFILE"])
    secrets = {
        "mcps": {
            "lead": {
                "slow": {"serverEnv": {"START_DELAY": "30", "PIDFILE": str(pidfile)}}
            }
        }
    }
    make_draft(client, home, lead=[slow], secrets=secrets)

    async def go() -> None:
        family_ = read_family(home / "drafts" / NAME)
        events = readiness.check(home / "drafts" / NAME, family_, NAME)
        async for event, data in events:
            if event == "ready" and data["state"] == "running":
                break
        deadline = time.monotonic() + 10
        while not pidfile.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert alive(int(pidfile.read_text()))
        await events.aclose()  # what a closed browser tab does to the stream

    asyncio.run(go())
    deadline = time.monotonic() + 5
    while alive(int(pidfile.read_text())) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(int(pidfile.read_text()))


def test_a_machine_without_a_posix_shell_is_told_so(
    client, home, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_draft(client, home, lead=[stdio("files")])
    monkeypatch.setattr(readiness, "os", types.SimpleNamespace(name="nt"))
    failure = error(save(client))
    assert (
        failure["code"] == "not_ready" and "Linux and macOS only" in failure["message"]
    )


# ---- hiding values ---------------------------------------------------------------------------------------------


def test_only_values_long_enough_to_be_told_apart_are_hidden() -> None:
    secrets = readiness.values.Secrets.model_validate(
        {
            "mcps": {
                "a": {"s": {"serverEnv": {"X": "abc", "Y": "abcd1234", "Z": "abcd"}}}
            },
            "hooks": {"a": {"h": {"K": "longer-value"}}},
        }
    )
    hide = readiness._hider(readiness._every_value(secrets))
    assert hide("abc abcd1234 abcd longer-value") == "abc ••• ••• •••"
    assert os.name == "posix"


# ---- servers that want a sign-in, and headers that a command prints -------------------------------------------


def external(url: str, server_id: str = "docs", **fields) -> dict:
    return {"id": server_id, "managedBy": "external", "url": url, **fields}


def sign_in_to(fake, home, agent: str = "lead", server_id: str = "docs") -> None:
    """What the editor's Sign in button does, for the draft's server."""
    from oauth_fake import Fake  # noqa: F401 - the fake is the caller's
    from signing import drive

    from protean.family import values
    from protean.family.schemas import McpEntry
    from protean.runtime.mcp import oauth

    server = McpEntry.model_validate(external(fake.url, server_id))
    t = oauth.target("draft", NAME, agent, server, values.McpValues())
    assert t
    asyncio.run(drive(t, server, home / "drafts" / NAME, fake))


def test_a_server_that_wants_a_sign_in_blocks_the_save_until_it_is_signed_in_to(
    client, home
) -> None:
    from oauth_fake import Fake

    with Fake() as fake:
        make_draft(client, home, lead=[external(fake.url)])
        failure = error(save(client))
        assert failure["code"] == "not_ready"
        (issue,) = failure["issues"]
        assert (issue["kind"], issue["agentId"], issue["itemId"], issue["field"]) == (
            "mcp",
            "lead",
            "docs",
            "oauth",
        )
        assert issue["message"] == (
            "Answered 401: this server needs a sign-in. Use Sign in on the server."
        )
        assert not saved(home)
        sign_in_to(fake, home)
        events = save(client)
        assert final(events, "docs")["state"] == "ok" and saved(home)
        assert "1 tool" in final(events, "docs")["detail"]
        # the sign-in is the saved family's now, and the draft's is gone with the draft
        kept = config.KEYS_DIR / "families" / NAME / "mcps" / "lead" / "docs.json"
        assert kept.is_file() and not (config.KEYS_DIR / "drafts" / NAME).exists()


def test_the_authorization_a_command_prints_is_the_servers_own_and_no_sign_in_is_asked(
    client, home
) -> None:
    from oauth_fake import Fake

    with Fake() as fake:
        fake.tokens["static"] = {
            "expires": time.time() + 3600,
            "scope": "",
            "client": "x",
        }
        helper = """printf '{"Authorization": "Bearer static"}'"""
        make_draft(client, home, lead=[external(fake.url, headersHelper=helper)])
        events = save(client)
        assert final(events, "docs")["state"] == "ok" and saved(home)
        assert ("POST", "/register") not in fake.log  # nothing was signed in to


def test_a_command_that_prints_no_headers_blocks_the_save_and_what_it_printed_is_not_shown(
    client, home, tmp_path, monkeypatch
) -> None:
    printed = tmp_path / "printed"
    printed.write_text("tok-abc-12345")  # a credential, not JSON
    monkeypatch.setenv("PRINTED", str(printed))
    make_draft(
        client,
        home,
        lead=[external("https://x.example/mcp", headersHelper='cat "$PRINTED"')],
    )
    events = save(client)
    (issue,) = error(events)["issues"]
    assert (issue["kind"], issue["itemId"], issue["field"]) == (
        "mcp",
        "docs",
        "headersHelper",
    )
    assert "must print one JSON object" in issue["message"]
    assert "tok-abc-12345" not in json.dumps(events)


def test_a_header_a_command_printed_never_shows_in_a_message(
    client, home, tmp_path, monkeypatch
) -> None:
    from oauth_fake import Fake

    printed = tmp_path / "printed"
    printed.write_text('{"X-Api-Key": "key-abcdef-123456"}')
    monkeypatch.setenv("PRINTED", str(printed))
    with Fake() as fake:  # it takes only the tokens it issued
        make_draft(
            client, home, lead=[external(fake.url, headersHelper='cat "$PRINTED"')]
        )
        events = save(client)
        assert "key-abcdef-123456" not in json.dumps(events)
        assert (
            error(events)["issues"][0]["field"] == "oauth"
        )  # still a server that wants a sign-in
