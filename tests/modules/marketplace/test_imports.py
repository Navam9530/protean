import asyncio
import io
import json
import stat
import zipfile

import httpx2
import httpx2_respx
import pytest
from helpers import Events, family, good_files, make_zip, parse_events

from protean import config
from protean.core import profile
from protean.modules.marketplace import importing as importer
from protean.modules.marketplace import search as service

API = "https://api.github.com"
SEARCH = f"{API}/search/repositories"
TREE = f"{API}/repos/me/code-crew/git/trees/HEAD"
README = f"{API}/repos/me/code-crew/readme"
ZIPBALL = f"{API}/repos/me/code-crew/zipball"
TAGS = f"{API}/repos/me/code-crew/tags"

ITEM = {
    "name": "code-crew",
    "description": "Reviews a diff.",
    "stargazers_count": 3,
    "license": {"spdx_id": "MIT"},
    "pushed_at": "2026-11-14T10:00:00Z",
    "owner": {"login": "me", "avatar_url": "https://avatars.example/me"},
}


@pytest.fixture(autouse=True)
def fresh_cache():
    service._cache.clear()


# ---- import ------------------------------------------------------------------------
def do_import(
    client, files: dict[str, str | bytes] | bytes, top: str = "me-code-crew-abc123"
) -> Events:
    """Run an import and return its events."""
    content = files if isinstance(files, bytes) else make_zip(files, top)
    with httpx2_respx.mock as m:
        m.get(ZIPBALL).mock(return_value=httpx2.Response(200, content=content))
        r = client.post("/api/imports/github/me/code-crew")
    assert r.status_code == 200, r.text
    return parse_events(r.text)


def test_import_downloads_the_chosen_version(client) -> None:
    content = make_zip(good_files(), "me-code-crew-abc123")
    with httpx2_respx.mock as m:
        route = m.get(f"{ZIPBALL}/v1.0.0").mock(
            return_value=httpx2.Response(200, content=content)
        )
        r = client.post("/api/imports/github/me/code-crew", json={"version": "v1.0.0"})
    assert route.called
    assert done(parse_events(r.text))["owner"] == "me"


def test_import_of_unknown_version_fails_with_not_found(client, home) -> None:
    with httpx2_respx.mock as m:
        m.get(f"{ZIPBALL}/v9").respond(404, json={})
        r = client.post("/api/imports/github/me/code-crew", json={"version": "v9"})
    events = parse_events(r.text)
    assert events[-1][0] == "error" and events[-1][1]["code"] == "not_found"
    assert not any((home / "imports").iterdir())


def done(events: Events) -> dict:
    assert events[-1][0] == "done", events[-3:]
    return events[-1][1]


def warned(events: Events) -> list[str]:
    return [data["message"] for event, data in events if event == "warning"]


def failed(events: Events) -> dict:
    assert events[-1][0] == "error", events[-3:]
    return events[-1][1]


def test_import_returns_the_family_and_keeps_a_draft(client, home) -> None:
    body = done(do_import(client, good_files()))
    assert set(body) == {"importId", "owner", "repo"}  # all the UI uses
    assert (body["owner"], body["repo"]) == ("me", "code-crew")
    folder = home / "imports" / body["importId"]
    assert (folder / "family.json").is_file() and (
        folder / "prompts" / "lead.md"
    ).is_file()
    assert [p.name for p in (home / "imports").iterdir()] == [
        body["importId"]
    ]  # no stray zip


def test_import_streams_stages_then_agents_then_done(client) -> None:
    events = do_import(client, good_files())
    stages = [(d["id"], d["state"]) for e, d in events if e == "stage"]
    assert stages == [
        ("download", "running"),
        ("download", "done"),
        ("extract", "running"),
        ("extract", "done"),
        ("schema", "running"),
        ("schema", "done"),
        ("agents", "running"),
        ("agents", "done"),
    ]
    names = [e for e, _ in events]
    assert names.index("tree") < names.index("agent")  # the tree arrives first
    assert names.count("done") == 1 and names[-1] == "done"
    checks = [(d["id"], d["check"], d["state"]) for e, d in events if e == "check"]
    assert ("lead", "prompt", "ok") in checks and ("reviewer", "mcps", "ok") in checks
    assert ("reviewer", "hooks", "ok") in checks
    assert len(checks) == 8  # 2 agents x prompt, skills, mcps, hooks
    agents = [(d["id"], d["state"]) for e, d in events if e == "agent"]
    assert agents == [
        ("lead", "running"),
        ("lead", "ok"),
        ("reviewer", "running"),
        ("reviewer", "ok"),
    ]


def test_missing_license_and_readme_are_warnings(client) -> None:
    files = good_files()
    del files["LICENSE"], files["README.md"]
    warnings = warned(do_import(client, files))
    assert any("No LICENSE" in w for w in warnings)
    assert any("No README" in w for w in warnings)


def test_discarding_an_import_deletes_its_folder(client, home) -> None:
    import_id = done(do_import(client, good_files()))["importId"]
    assert (home / "imports" / import_id).is_dir()
    assert client.delete(f"/api/imports/{import_id}").status_code == 204
    assert not (home / "imports" / import_id).exists()
    assert client.delete(f"/api/imports/{import_id}").status_code == 204  # idempotent


def test_discard_refuses_ids_that_are_not_import_ids(client, home) -> None:
    (home / "families").mkdir(parents=True, exist_ok=True)
    assert client.delete("/api/imports/..%2Ffamilies").status_code in (404, 405, 422)
    assert client.delete("/api/imports/not-an-id").status_code == 422
    assert (home / "families").is_dir()


def test_every_failing_agent_is_reported_before_the_error(client) -> None:
    files = good_files()
    del files["prompts/lead.md"], files["prompts/reviewer.md"]
    events = do_import(client, files)
    failing = [d["id"] for e, d in events if e == "agent" and d["state"] == "error"]
    assert failing == ["lead", "reviewer"]
    stages = [(d["id"], d["state"]) for e, d in events if e == "stage"]
    assert ("agents", "error") in stages
    assert failed(events)["code"] == "invalid_family"


def test_warnings_are_streamed_and_end_the_agents_stage_with_a_warning(client) -> None:
    events = do_import(client, good_files(**{"prompts/ghost.md": "x"}))
    assert [e for e, _ in events].count("warning") == 1
    stages = {d["id"]: d["state"] for e, d in events if e == "stage"}
    assert stages["agents"] == "warning"


def test_a_client_that_goes_away_leaves_no_folder(client, home) -> None:
    async def abandon() -> None:
        content = make_zip(good_files())
        with httpx2_respx.mock as m:
            m.get(ZIPBALL).mock(return_value=httpx2.Response(200, content=content))
            events = importer.import_repo("me", "code-crew")
            async for event, data in events:
                if (event, data.get("id"), data.get("state")) == (
                    "stage",
                    "extract",
                    "done",
                ):
                    break
            assert any((home / "imports").iterdir())  # the folder exists mid-import
            await events.aclose()  # what a disconnect does

    asyncio.run(abandon())
    assert list((home / "imports").iterdir()) == []


def test_import_rejects_missing_prompt_skill_and_mcp_folders(client) -> None:
    fam = family()
    fam["agents"]["skills"] = [{"id": "pr-review"}]
    fam["agents"]["mcps"] = [
        {
            "id": "files",
            "managedBy": "harness",
            "transport": "stdio",
            "command": "python3",
            "args": ["server.py"],
            "cwd": "files",
        }
    ]
    files: dict[str, str | bytes] = {
        "family.json": json.dumps(fam),
        "prompts/lead.md": "x",
    }
    error = failed(do_import(client, files))
    assert error["code"] == "invalid_family"
    message = error["message"]
    for path in ("prompts/reviewer.md", "skills/lead/pr-review/", "mcps/lead/files/"):
        assert path in message


def test_import_rejects_a_skill_folder_without_a_skill_md(client) -> None:
    fam = family()
    fam["agents"]["skills"] = [{"id": "pr-review"}]
    files = good_files(**{"skills/lead/pr-review/notes.md": "x"})
    files["family.json"] = json.dumps(fam)
    error = failed(do_import(client, files))
    assert error["code"] == "invalid_family"
    assert "skills/lead/pr-review/SKILL.md" in error["message"]


def test_external_mcp_needs_no_folder(client) -> None:
    fam = family()
    fam["agents"]["mcps"] = [
        {"id": "github", "managedBy": "external", "url": "https://x/mcp"}
    ]
    files = good_files()
    files["family.json"] = json.dumps(fam)
    done(do_import(client, files))


def test_files_not_listed_in_family_json_are_reported_and_ignored(client) -> None:
    files = good_files(
        **{
            "prompts/ghost.md": "x",
            "skills/lead/stray/SKILL.md": "x",
            "mcps/reviewer/stray/server.py": "x",
            "skills/nobody/x/SKILL.md": "x",
        }
    )
    warnings = warned(do_import(client, files))
    for path in (
        "prompts/ghost.md",
        "skills/lead/stray/",
        "mcps/reviewer/stray/",
        "skills/nobody/",
    ):
        assert any(path in w for w in warnings), path


def test_prompt_key_in_family_json_is_rejected(client) -> None:
    fam = family()
    fam["agents"]["prompt"] = "inline prompt"
    files = good_files()
    files["family.json"] = json.dumps(fam)
    invalid(client, files, "agents.prompt")


@pytest.mark.parametrize(
    ("agent_changes", "message"),
    [
        ({"skills": [{"id": "a"}, {"id": "a"}]}, "same skill twice"),
        ({"skills": [{"id": "../escape"}]}, "lowercase letters"),
        (
            {"mcps": [{"id": "m", "managedBy": "external", "url": "u"}] * 2},
            "same MCP server twice",
        ),
        (
            {"mcps": [{"id": "../m", "managedBy": "external", "url": "u"}]},
            "lowercase letters",
        ),
    ],
)
def test_import_rejects_unsafe_or_duplicate_skill_and_mcp_ids(
    client, agent_changes, message
) -> None:
    fam = family()
    fam["agents"].update(agent_changes)
    files = good_files()
    files["family.json"] = json.dumps(fam)
    invalid(client, files, message)


def test_tool_aliases_are_accepted_but_plain_aliases_are_not(client) -> None:
    def with_field(field: str) -> dict[str, str | bytes]:
        fam = family()
        fam["agents"]["mcps"] = [
            {
                "id": "gh",
                "managedBy": "external",
                "url": "u",
                "disabledTools": ["x"],
                field: {"a": "b"},
            }
        ]
        files = good_files()
        files["family.json"] = json.dumps(fam)
        return files

    done(do_import(client, with_field("toolAliases")))
    invalid(client, with_field("aliases"), "aliases")


def test_import_accepts_present_skill_and_mcp_folders(client) -> None:
    fam = family()
    fam["agents"]["skills"] = [{"id": "pr-review"}]
    fam["agents"]["mcps"] = [
        {
            "id": "files",
            "managedBy": "harness",
            "transport": "stdio",
            "command": "python3",
            "args": ["server.py"],
            "cwd": "files",
        }
    ]
    files = good_files(
        **{"skills/lead/pr-review/SKILL.md": "s", "mcps/lead/files/server.py": "m"}
    )
    files["family.json"] = json.dumps(fam)
    events = do_import(client, files)
    assert done(events) and warned(events) == []


def invalid(client, files, message: str) -> None:
    error = failed(do_import(client, files))
    assert error["code"] == "invalid_family"
    assert message in error["message"]


def test_import_rejects_a_repo_without_family_json(client) -> None:
    invalid(client, {"README.md": "hi"}, "family.json was not found")


def test_import_rejects_broken_json(client) -> None:
    invalid(client, {"family.json": "{nope"}, "not valid JSON")


def test_import_rejects_duplicate_agent_ids(client) -> None:
    fam = family()
    twin = {**fam["agents"]["sub-agents"][0], "name": "another reviewer"}
    fam["agents"]["sub-agents"].append(twin)  # a new name, the same id
    invalid(client, {"family.json": json.dumps(fam)}, "share the id “reviewer”")


def test_import_rejects_sub_agents_that_share_a_name(client) -> None:
    fam = family()
    twin = {**fam["agents"]["sub-agents"][0], "id": "reviewer-2", "name": "Reviewer "}
    fam["agents"]["sub-agents"].append(twin)  # same name apart from case and spaces
    invalid(client, {"family.json": json.dumps(fam)}, "two sub-agents are named")


@pytest.mark.parametrize("old_key", ["name", "description", "version"])
def test_import_rejects_the_fields_a_family_no_longer_has(client, old_key) -> None:
    fam = family()
    fam[old_key] = "x"
    invalid(client, {"family.json": json.dumps(fam)}, old_key)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"familyVersion": "1.2"}, "must look like 1.2.3"),
        ({"schemaVersion": 2}, "Update Protean"),
        ({"schemaVersion": 0}, "schemaVersion"),
        ({"schemaVersion": "1"}, "schemaVersion"),
        ({"surprise": True}, "surprise"),
    ],
)
def test_import_rejects_schema_violations(client, changes, message) -> None:
    invalid(client, {"family.json": json.dumps(family(**changes))}, message)


def test_import_rejects_canvas_positions(client) -> None:
    """Positions are not part of a family: the UI lays the tree out itself."""
    fam = family()
    fam["agents"]["position"] = {"x": 0, "y": 0}
    invalid(client, {"family.json": json.dumps(fam)}, "position")


def test_import_rejects_a_bad_agent_id(client) -> None:
    fam = family()
    fam["agents"]["id"] = "Lead Agent"
    invalid(client, {"family.json": json.dumps(fam)}, "lowercase letters")


@pytest.mark.parametrize(
    ("mcp", "message"),
    [
        ({"id": "a", "managedBy": "external"}, "need a url"),
        (
            {
                "id": "a",
                "managedBy": "external",
                "url": "https://x",
                "transport": "http",
            },
            "cannot set transport",
        ),
        ({"id": "a", "managedBy": "harness"}, "need a transport"),
        (
            {"id": "a", "managedBy": "harness", "transport": "stdio"},
            "need a command",
        ),
        (
            {
                "id": "a",
                "managedBy": "harness",
                "transport": "stdio",
                "command": "  ",
            },
            "need a command",
        ),
        (
            {
                "id": "a",
                "managedBy": "harness",
                "transport": "stdio",
                "command": "node",
                "url": "http://x",
            },
            "cannot set url",
        ),
        (
            {
                "id": "a",
                "managedBy": "harness",
                "transport": "http",
                "command": "node",
                "url": "http://x",
            },
            "have a port and a path, not a url",
        ),
        (
            {
                "id": "a",
                "managedBy": "harness",
                "transport": "http",
                "command": "node",
                "port": 70000,
            },
            "must be a port number",
        ),
        (
            {
                "id": "a",
                "managedBy": "harness",
                "transport": "http",
                "command": "node",
                "path": "mcp",
            },
            "must start with /",
        ),
        (
            {
                "id": "a",
                "managedBy": "harness",
                "transport": "stdio",
                "command": "node",
                "port": 8000,
            },
            "stdio MCP servers have no port or path",
        ),
        (
            {"id": "a", "managedBy": "external", "url": "https://x", "scope": "all"},
            "cannot set transport, command, args",
        ),
        (
            {
                "id": "a",
                "managedBy": "harness",
                "transport": "http",
                "command": "node",
                "port": 8000,
                "scope": "chat",
            },
            "a fixed port can run only one copy",
        ),
        (
            {
                "id": "a",
                "managedBy": "external",
                "url": "https://x",
                "command": "node",
            },
            "cannot set transport, command, args",
        ),
        (
            {
                "id": "a",
                "managedBy": "external",
                "url": "https://x",
                "args": ["x"],
            },
            "cannot set transport, command, args",
        ),
    ],
)
def test_import_rejects_mcp_rule_violations(client, mcp, message) -> None:
    fam = family()
    fam["agents"]["mcps"] = [mcp]
    invalid(client, {"family.json": json.dumps(fam)}, message)


def test_failed_import_leaves_no_draft(client, home) -> None:
    do_import(client, {"README.md": "hi"})
    assert list((home / "imports").iterdir()) == []


def test_import_rejects_path_escape(client) -> None:
    invalid(client, make_zip({"../evil.txt": "x", **good_files()}), "unsafe path")


def test_import_rejects_symlinks(client) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        link = zipfile.ZipInfo("top/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(link, "/etc/passwd")
        z.writestr("top/family.json", json.dumps(family()))
    invalid(client, buf.getvalue(), "symlink")


def test_import_rejects_too_many_files(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "MAX_FILES", 3)
    events = do_import(client, good_files(**{"a.txt": "1", "b.txt": "2"}))
    assert failed(events)["code"] == "too_large"


def test_import_rejects_oversized_contents(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "MAX_UNZIPPED_BYTES", 1000)
    events = do_import(client, good_files(**{"big.bin": b"x" * 5000}))
    assert failed(events)["code"] == "too_large"


def test_import_rejects_oversized_download(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "MAX_ZIP_BYTES", 100)
    error = failed(do_import(client, good_files()))
    assert error["code"] == "too_large"
    assert "download" in error["message"]


def test_import_of_unknown_repo(client) -> None:
    with httpx2_respx.mock as m:
        m.get(ZIPBALL).respond(404, json={})
        r = client.post("/api/imports/github/me/code-crew")
    assert failed(parse_events(r.text))["code"] == "repo_not_found"


def test_import_rejects_a_broken_archive(client) -> None:
    assert failed(do_import(client, b"this is not a zip"))["code"] == "github_error"


def test_import_needs_a_local_origin(client) -> None:
    r = client.post(
        "/api/imports/github/me/code-crew",
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403


# ---- upload of a local folder ----------------------------------------------------------
def do_upload(client, files: dict[str, str | bytes], top="code-crew"):
    parts = [
        (
            "files",
            (
                f"{top}/{path}",
                content if isinstance(content, bytes) else content.encode(),
            ),
        )
        for path, content in files.items()
    ]
    r = client.post("/api/imports/upload", files=parts)
    assert r.status_code == 200, r.text
    return parse_events(r.text)


def test_an_uploaded_folder_is_validated_like_an_import(client, home) -> None:
    profile.set_github("me", None)
    body = done(do_upload(client, good_files()))
    assert (body["owner"], body["repo"]) == ("me", "code-crew")
    assert (home / "imports" / body["importId"] / "family.json").is_file()


def test_an_uploaded_folder_with_a_missing_prompt_is_refused_and_removed(
    client, home
) -> None:
    profile.set_github("me", None)
    files = good_files()
    del files["prompts/reviewer.md"]
    events = do_upload(client, files)
    assert failed(events)["code"] == "invalid_family"
    assert list((home / "imports").iterdir()) == []


def test_an_uploaded_folder_cannot_escape_or_bring_git_history(client, home) -> None:
    profile.set_github("me", None)
    body = done(do_upload(client, {**good_files(), ".git/config": "x"}))
    assert not (home / "imports" / body["importId"] / ".git").exists()
    events = do_upload(client, {**good_files(), "../evil.txt": "x"})
    assert "unsafe path" in failed(events)["message"]
    assert not (home / "evil.txt").exists()


def upload_refused(client, names: list[str]):
    parts = [("files", (name, b"1")) for name in names]
    r = client.post("/api/imports/upload", files=parts)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"
    return r.json()["error"]["message"]


def test_an_upload_is_named_after_its_folder(client) -> None:
    profile.set_github("me", None)
    body = done(do_upload(client, good_files(), top="My_Crew.v2"))
    assert (body["owner"], body["repo"]) == ("me", "My_Crew.v2")


def test_an_upload_needs_a_usable_folder_name(client) -> None:
    assert "rename the folder" in upload_refused(client, ["my family/family.json"])
    assert "rename the folder" in upload_refused(client, ["../family.json"])


def test_an_upload_must_be_one_folder(client) -> None:
    assert "loose files" in upload_refused(client, ["family.json"])
    assert "one folder" in upload_refused(client, ["a/family.json", "b/x.md"])
    r = client.post("/api/imports/upload", files=[])
    assert r.status_code == 422


def test_a_family_may_not_choose_a_model(client) -> None:
    agents = {**family()["agents"], "model": {"provider": "anthropic", "name": "m"}}
    events = do_import(
        client, good_files(**{"family.json": json.dumps(family(agents=agents))})
    )
    assert events[-1][0] == "error" and "model" in events[-1][1]["message"]
