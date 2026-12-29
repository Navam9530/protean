"""The issues of a draft: what is wrong, or worth fixing, and exactly where, so the canvas can show it."""

import json

import pytest
from helpers import family, good_files, make_import, parse_events

from protean.core import profile

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def draft(client) -> dict:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    made = client.get(SHOWN).json()
    made["prompts"]["root"] = "You lead."  # what a blank draft still lacks
    return made


def not_about_prompts(issues: list[dict]) -> list[dict]:
    """The sub-agents these tests add have no prompts, which is not what they are about."""
    return [i for i in issues if i["field"] != "prompt"]


def put(client, body: dict):
    r = client.put(URL, json=body)
    assert r.status_code == 200, r.text
    return r.json()["issues"]


def agent(agent_id: str, **fields) -> dict:
    found = {
        "id": agent_id,
        "name": agent_id,
        "description": "d",
        "mcps": [],
        "skills": [],
        "sub-agents": [],
    }
    return {**found, **fields}


def of(issues: list[dict], **where) -> list[dict]:
    return [i for i in issues if all(i.get(k) == v for k, v in where.items())]


# ---- a draft that is being built ----------------------------------------------------------------


def test_a_blank_draft_only_wants_a_prompt(draft) -> None:
    assert [
        (i["severity"], i["kind"], i["agentId"], i["field"]) for i in draft["issues"]
    ] == [("error", "agent", "root", "prompt")]


def test_a_blank_description_and_a_missing_prompt_are_both_errors(
    client, draft
) -> None:
    draft["family"]["agents"]["sub-agents"] = [agent("helper", description="")]
    draft["prompts"] = {"root": "You lead.", "helper": ""}
    issues = put(client, draft)
    assert {(i["severity"], i["agentId"], i["field"]) for i in issues} == {
        ("error", "helper", "description"),  # mandatory: a parent reads it
        ("error", "helper", "prompt"),
    }


def test_an_error_comes_before_the_warnings(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {"id": "m", "managedBy": "harness", "transport": "stdio"}
    ]
    issues = put(client, draft)
    severities = [i["severity"] for i in issues]
    assert (
        severities == sorted(severities, key=lambda s: s != "error")
        and severities[0] == "error"
    )


def test_the_autosave_and_a_read_agree(client, draft) -> None:
    draft["family"]["agents"]["sub-agents"] = [agent("helper", description="")]
    saved = put(client, draft)
    assert client.get(SHOWN).json()["issues"] == saved


# ---- MCP servers ----------------------------------------------------------------------------------


def test_a_harness_server_without_a_command_is_pinned_to_it_and_needs_no_folder(
    client, draft
) -> None:
    draft["family"]["agents"]["mcps"] = [
        {"id": "files", "managedBy": "harness", "transport": "stdio"}
    ]
    issues = put(client, draft)
    here = {"kind": "mcp", "agentId": "root", "itemId": "files", "severity": "error"}
    assert [i["field"] for i in of(issues, **here)] == ["command"]
    assert (
        of(issues, field="command")[0]["message"]
        == "harness-managed MCP servers need a command"
    )


def test_a_server_protean_runs_takes_no_url(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {
            "id": "docs",
            "managedBy": "harness",
            "transport": "http",
            "command": "node",
            "url": "http://x",
        }
    ]
    assert [
        i["field"] for i in of(put(client, draft), itemId="docs", severity="error")
    ] == ["url"]


def test_a_server_that_is_finished_has_no_error(client, draft, home) -> None:
    draft["family"]["agents"]["mcps"] = [
        {
            "id": "files",
            "managedBy": "harness",
            "transport": "stdio",
            "command": "python3",
            "args": ["server.py"],
            "cwd": "code",
        }
    ]
    parts = [("files", ("code/server.py", b"x"))]
    assert client.put(f"{URL}/agents/root/mcps/code", files=parts).status_code == 200
    assert of(put(client, draft), severity="error") == []


def test_a_server_that_needs_no_code_has_no_folder_to_miss(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {
            "id": "notion",
            "managedBy": "harness",
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "@notionhq/notion-mcp-server"],
        }
    ]
    assert of(put(client, draft), severity="error") == []


def test_a_server_whose_folder_is_not_uploaded_is_pinned_to_its_cwd(
    client, draft
) -> None:
    draft["family"]["agents"]["mcps"] = [
        {
            "id": "files",
            "managedBy": "harness",
            "transport": "stdio",
            "command": "python3",
            "args": ["server.py"],
            "cwd": "code",
        }
    ]
    issues = of(put(client, draft), kind="mcp", itemId="files", field="cwd")
    assert [(i["severity"], i["agentId"], i["message"]) for i in issues] == [
        ("error", "root", "The folder mcps/root/code/ is not uploaded yet.")
    ]


def test_an_external_server_cannot_have_a_cwd(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {"id": "docs", "managedBy": "external", "url": "https://x", "cwd": "code"}
    ]
    flagged = of(put(client, draft), kind="mcp", itemId="docs", field="cwd")
    assert [i["message"] for i in flagged] == [
        "external MCP servers cannot set transport, command, args, cwd, port, path, scope or serverEnv"
    ]


def test_a_name_without_a_value_points_at_the_name(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {
            "id": "github",
            "managedBy": "external",
            "url": "https://x",
            "clientHeaders": ["Authorization", "X-Org"],
        }
    ]
    draft["secrets"] = {
        "mcps": {"root": {"github": {"clientHeaders": {"X-Org": "acme"}}}}
    }
    missing = of(put(client, draft), kind="mcp", itemId="github", field="clientHeaders")
    assert [(i["name"], i["message"]) for i in missing] == [
        ("Authorization", "Authorization needs a value.")
    ]


def test_a_repeated_mcp_id_flags_each_server(client, draft) -> None:
    server = {"id": "same", "managedBy": "external", "url": "https://x"}
    draft["family"]["agents"]["mcps"] = [server, {**server}]
    flagged = of(put(client, draft), kind="mcp", itemId="same", field="id")
    assert (
        len(flagged) == 1 and flagged[0]["message"] == "lists the same MCP server twice"
    )


# ---- skills ----------------------------------------------------------------------------------------


def test_a_skill_without_a_folder_or_a_value(client, draft) -> None:
    draft["family"]["agents"]["skills"] = [{"id": "lint", "env": ["TOKEN"]}]
    issues = of(put(client, draft), kind="skill", agentId="root", itemId="lint")
    assert {(i["field"], i.get("name")) for i in issues} == {
        ("folder", None),
        ("env", "TOKEN"),
    }


def test_a_skill_folder_without_a_skill_md_is_flagged_on_its_folder(
    client, draft, home
) -> None:
    draft["family"]["agents"]["skills"] = [{"id": "lint"}]
    folder = home / "drafts" / NAME / "skills" / "root" / "lint"
    folder.mkdir(parents=True)
    (folder / "notes.md").write_text("x")
    issues = of(put(client, draft), kind="skill", agentId="root", itemId="lint")
    assert [(i["severity"], i["field"], i["message"]) for i in issues] == [
        ("error", "folder", "The skill’s folder has no SKILL.md.")
    ]
    (folder / "SKILL.md").write_text("no frontmatter: the contents are not checked")
    assert of(put(client, draft), kind="skill") == []


# ---- sub-agents ------------------------------------------------------------------------------------


def test_two_sub_agents_with_one_name_are_both_flagged_on_their_name(
    client, draft
) -> None:
    draft["family"]["agents"]["sub-agents"] = [
        agent("one", name="Helper"),
        agent("two", name="helper"),
        agent("three"),
    ]
    flagged = not_about_prompts(of(put(client, draft), severity="error"))
    assert [(i["kind"], i["agentId"], i["field"]) for i in flagged] == [
        ("agent", "one", "name"),
        ("agent", "two", "name"),
    ]


def test_an_error_deep_in_the_tree_names_the_deep_agent(client, draft) -> None:
    deep = agent("deep", mcps=[{"id": "m", "managedBy": "external"}])  # no url
    draft["family"]["agents"]["sub-agents"] = [agent("mid", **{"sub-agents": [deep]})]
    flagged = not_about_prompts(of(put(client, draft), severity="error"))
    assert [(i["agentId"], i["itemId"], i["field"]) for i in flagged] == [
        ("deep", "m", "url")
    ]


# ---- hooks -----------------------------------------------------------------------------------------


def test_a_hook_is_pinned_to_its_fields(client, draft) -> None:
    draft["family"]["agents"]["hooks"] = [
        {"id": "empty", "event": "turnEnd", "action": " "},
        {"id": "folder", "event": "turnEnd", "action": "python3 run.py", "cwd": "nope"},
        {"id": "secret", "event": "agentEnd", "action": "echo", "env": ["API_KEY"]},
    ]
    found = {
        (i["itemId"], i["field"], i.get("name"))
        for i in of(put(client, draft), kind="hook", severity="error")
    }
    assert found == {
        ("empty", "action", None),
        ("folder", "cwd", None),
        ("secret", "env", "API_KEY"),
    }
    assert {i["agentId"] for i in of(put(client, draft), kind="hook")} == {"root"}


def test_hooks_that_share_a_command_for_two_events_are_warned_not_blocked(
    client, draft
) -> None:
    same = {"action": "python3 log.py", "cwd": "log"}
    draft["family"]["agents"]["hooks"] = [
        {"id": "a", "event": "turnStart", **same},
        {"id": "b", "event": "turnEnd", **same},
    ]
    issues = of(put(client, draft), kind="hook", severity="warning")
    assert {i["itemId"] for i in issues} == {"a", "b"} and "same command as “b”" in of(
        issues, itemId="a"
    )[0]["message"]


def test_a_repeated_hook_id_flags_each_hook(client, draft) -> None:
    draft["family"]["agents"]["hooks"] = [
        {"id": "x", "event": "turnStart", "action": "echo 1"},
        {"id": "x", "event": "turnEnd", "action": "echo 2"},
    ]
    flagged = of(put(client, draft), kind="hook", field="id")
    assert len(flagged) == 1 and flagged[0]["message"] == "two hooks share the id “x”"


# ---- a failed save says exactly what and where ---------------------------------------------------------


def save(client) -> tuple[str, dict]:
    return parse_events(client.post(f"{URL}/save", json={}).text)[-1]


def test_a_save_that_fails_on_the_schema_lists_every_complaint(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {"id": "files", "managedBy": "harness", "transport": "stdio"},
        {"id": "docs", "managedBy": "external"},
    ]
    draft["prompts"] = {"root": "x"}
    put(client, draft)
    event, data = save(client)
    assert event == "error" and data["code"] == "invalid_family"
    assert {(i["itemId"], i["field"]) for i in data["issues"]} == {
        ("files", "command"),
        ("docs", "url"),
    }


def test_a_save_that_fails_on_a_missing_folder_points_at_it(client, draft) -> None:
    draft["family"]["agents"]["skills"] = [{"id": "lint"}]
    draft["family"]["agents"]["hooks"] = [
        {"id": "h", "event": "turnEnd", "action": "echo", "cwd": "gone"}
    ]
    draft["prompts"] = {"root": "x"}
    put(client, draft)
    event, data = save(client)
    assert event == "error"
    # everything that is missing, at once, though the save stopped at the agents
    assert [
        (i["kind"], i.get("agentId"), i["itemId"], i["field"]) for i in data["issues"]
    ] == [("skill", "root", "lint", "folder"), ("hook", "root", "h", "cwd")]


def test_a_save_that_fails_on_a_missing_skill_md_points_at_the_skill(
    client, draft, home
) -> None:
    draft["family"]["agents"]["skills"] = [{"id": "lint"}]
    folder = home / "drafts" / NAME / "skills" / "root" / "lint"
    folder.mkdir(parents=True)
    (folder / "notes.md").write_text("x")
    draft["prompts"] = {"root": "x"}
    put(client, draft)
    event, data = save(client)
    assert event == "error" and data["code"] == "invalid_family"
    assert "skills/root/lint/SKILL.md" in data["message"]
    assert [(i["kind"], i["itemId"], i["field"]) for i in data["issues"]] == [
        ("skill", "lint", "folder")
    ]


def test_a_save_that_fails_on_missing_values_lists_each_name(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {
            "id": "g",
            "managedBy": "external",
            "url": "https://x",
            "clientHeaders": ["A", "B"],
        }
    ]
    draft["family"]["agents"]["hooks"] = [
        {"id": "h", "event": "agentEnd", "action": "echo", "env": ["C"]}
    ]
    draft["prompts"] = {"root": "x"}
    put(client, draft)
    event, data = save(client)
    assert event == "error" and data["message"].startswith("3 values are not set")
    assert [
        (i["kind"], i.get("itemId"), i["field"], i["name"]) for i in data["issues"]
    ] == [
        ("mcp", "g", "clientHeaders", "A"),
        ("mcp", "g", "clientHeaders", "B"),
        ("hook", "h", "env", "C"),
    ]


def test_an_http_error_about_a_family_carries_the_issues_too(client, home) -> None:
    bad = family()
    bad["agents"]["hooks"] = [{"id": "h", "event": "turnEnd", "action": "  "}]
    files = {**good_files(), "family.json": json.dumps(bad)}
    make_import(home, files)
    r = client.post(
        "/api/drafts",
        json={"kind": "import", "importId": "a" * 32, "owner": "me", "repo": "my-crew"},
    )
    assert r.status_code == 422
    issues = r.json()["error"]["issues"]
    assert [(i["kind"], i["agentId"], i["itemId"], i["field"]) for i in issues] == [
        ("hook", "lead", "h", "action")
    ]


# ---- saved families -----------------------------------------------------------------------------------


def test_a_saved_family_reports_its_advice_without_blocking(client, home) -> None:
    make_import(home, good_files())
    client.post(
        "/api/drafts",
        json={"kind": "import", "importId": "a" * 32, "owner": "me", "repo": "my-crew"},
    )
    assert parse_events(client.post(f"{URL}/save", json={}).text)[-1][0] == "done"
    issues = client.get(f"/api/families/{NAME}").json()["issues"]
    assert {i["severity"] for i in issues} <= {
        "warning"
    }  # a family that saved has no error


def test_an_agent_without_a_prompt_stops_a_save(client, draft) -> None:
    draft["family"]["agents"]["sub-agents"] = [agent("helper")]
    draft["prompts"]["helper"] = "  "
    put(client, draft)
    events = parse_events(client.post(f"{URL}/save").text)
    assert events[-1][0] == "error"
    assert events[-1][1]["message"] == "1 agent has no prompt."
    assert [(i["agentId"], i["field"]) for i in events[-1][1]["issues"]] == [
        ("helper", "prompt")
    ]
