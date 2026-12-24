"""The folder of a harness-managed MCP server: optional, named by `cwd` (mcps/<agent>/<cwd>/), and
shared by the servers that name it. A server with no `cwd` needs no folder and runs in the family
folder."""

import json

import httpx2
import httpx2_respx
import pytest
from helpers import family, good_files, make_import, make_zip, parse_events

from protean.core import profile

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
FILES = {
    "id": "files",
    "managedBy": "harness",
    "transport": "stdio",
    "command": "python3",
    "args": ["server.py"],
    "cwd": "code",
}
NOTION = {  # nothing to ship: a published server started by a command
    "id": "notion",
    "managedBy": "harness",
    "transport": "stdio",
    "command": "npx",
    "args": ["-y", "@notionhq/notion-mcp-server"],
}


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def draft(client) -> None:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})


def upload(client, cwd="code", files=None, agent="root"):
    files = files or {"server.py": "print(1)"}
    parts = [("files", (f"{cwd}/{p}", t.encode())) for p, t in files.items()]
    return client.put(f"{URL}/agents/{agent}/mcps/{cwd}", files=parts)


def set_mcps(client, mcps, agent="root") -> None:
    doc = client.get(SHOWN).json()
    root = doc["family"]["agents"]
    if agent == "root":
        root["mcps"] = mcps
    else:
        child = {
            "id": agent,
            "name": agent,
            "description": "An agent.",
            "mcps": mcps,
            "skills": [],
            "sub-agents": [],
        }
        root["sub-agents"] = [child]
        doc["prompts"][agent] = "You help."
    doc["prompts"]["root"] = "You lead."
    assert client.put(URL, json=doc).status_code == 200


def save(client) -> list:
    return parse_events(client.post(f"{URL}/save", json={}).text)


def stage_states(events) -> dict:
    return {d["id"]: d["state"] for e, d in events if e == "stage"}


# ---- schema and upload ---------------------------------------------------------------------


def test_a_harness_server_needs_no_folder_and_no_cwd(client, home, draft) -> None:
    set_mcps(client, [NOTION])
    assert save(client)[-1][0] == "done"
    saved = home / "families" / NAME
    assert not (saved / "mcps").exists()
    agents = json.loads((saved / "family.json").read_text())["agents"]
    assert "cwd" not in agents["mcps"][0]


def test_a_folder_is_stored_under_its_agent_by_its_cwd(client, home, draft) -> None:
    r = upload(client, files={"server.py": "x", "lib/util.py": "y"})
    assert r.status_code == 200 and r.json()["files"] == 2
    base = home / "drafts" / NAME / "mcps" / "root" / "code"
    assert (base / "server.py").is_file() and (base / "lib" / "util.py").is_file()


def test_a_cwd_is_a_plain_folder_name(client, home, draft) -> None:
    doc = client.get(SHOWN).json()
    doc["family"]["agents"]["mcps"] = [{**FILES, "cwd": "../x"}]
    r = client.put(URL, json=doc)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_draft"


# ---- save ----------------------------------------------------------------------------------


def test_save_copies_the_cwd_folder_and_leaves_unlisted_ones(
    client, home, draft
) -> None:
    upload(client, "code")
    upload(client, "stray")
    set_mcps(client, [FILES])
    events = save(client)
    assert events[-1][0] == "done"
    assert any("mcps/root/stray/" in d["message"] for e, d in events if e == "warning")
    saved = home / "families" / NAME
    assert (saved / "mcps" / "root" / "code" / "server.py").is_file()
    assert not (saved / "mcps" / "root" / "stray").exists()


def test_a_missing_cwd_folder_fails_the_agents_stage(client, home, draft) -> None:
    set_mcps(client, [FILES])
    events = save(client)
    assert events[-1][0] == "error" and "mcps/root/code/" in events[-1][1]["message"]
    assert stage_states(events)["agents"] == "error"
    issues = events[-1][1]["issues"]
    assert [(i["kind"], i["agentId"], i["itemId"], i["field"]) for i in issues] == [
        ("mcp", "root", "files", "cwd")
    ]


def test_servers_may_share_a_folder(client, home, draft) -> None:
    upload(client, files={"a.py": "x", "b.py": "y"})
    second = {**FILES, "id": "other", "args": ["b.py"]}
    set_mcps(client, [{**FILES, "args": ["a.py"]}, second])
    assert save(client)[-1][0] == "done"
    base = home / "families" / NAME / "mcps" / "root"
    assert [p.name for p in base.iterdir()] == ["code"]


def test_the_servers_of_a_sub_agent_have_their_folders_under_that_agent(
    client, home, draft
) -> None:
    upload(client, agent="helper")
    set_mcps(client, [FILES], agent="helper")
    assert save(client)[-1][0] == "done"
    saved = home / "families" / NAME / "mcps"
    assert (saved / "helper" / "code" / "server.py").is_file()
    assert not (saved / "root").exists()


def test_a_folder_named_after_the_server_and_not_by_a_cwd_is_ignored(
    client, home, draft
) -> None:
    upload(client, "files")  # mcps/root/files/, which no entry names any more
    upload(client, "code")
    set_mcps(client, [FILES])
    events = save(client)
    assert events[-1][0] == "done"
    assert any("mcps/root/files/" in d["message"] for e, d in events if e == "warning")
    assert not (home / "families" / NAME / "mcps" / "root" / "files").exists()


# ---- import and reveal -----------------------------------------------------------------------


def test_an_import_brings_the_folders_its_servers_name(client, home) -> None:
    fam = family()
    fam["agents"]["mcps"] = [FILES, NOTION]
    files = {"family.json": json.dumps(fam), "mcps/lead/code/server.py": "x"}
    make_import(home, good_files(**files))
    r = client.post(
        "/api/drafts",
        json={"kind": "import", "importId": "a" * 32, "owner": "me", "repo": "my-crew"},
    )
    assert r.status_code == 201
    assert (home / "drafts" / NAME / "mcps" / "lead" / "code" / "server.py").is_file()


def test_an_import_whose_server_names_a_missing_folder_fails(client, home) -> None:
    fam = family()
    fam["agents"]["mcps"] = [FILES]
    files = good_files(**{"family.json": json.dumps(fam)})
    with httpx2_respx.mock as m:
        m.get("https://api.github.com/repos/me/code-crew/zipball").mock(
            return_value=httpx2.Response(200, content=make_zip(files))
        )
        events = parse_events(client.post("/api/imports/github/me/code-crew").text)
    assert events[-1][0] == "error" and "mcps/lead/code/" in events[-1][1]["message"]


def test_a_server_folder_is_opened_by_its_cwd(client, home, draft, monkeypatch) -> None:
    from protean.modules.items import reveal as service

    calls: list = []
    monkeypatch.setattr(service, "open_folder", calls.append)
    upload(client)
    body = {
        "scope": "draft",
        "name": NAME,
        "kind": "mcps",
        "agentId": "root",
        "itemId": "code",
    }
    assert (
        client.post(
            f"/api/families/{NAME}/reveal",
            json={k: v for k, v in body.items() if k not in ("scope", "name")},
        ).status_code
        == 204
    )
    assert calls == [home / "drafts" / NAME / "mcps" / "root" / "code"]


# ---- merge -----------------------------------------------------------------------------------


def helper_files(mcps, name="helper", prompt="You help.", **extra) -> dict:
    root = {
        "id": "helper",
        "name": name,
        "description": "Coordinates the family and delegates work to sub-agents.",
        "mcps": mcps,
        "skills": [],
        "sub-agents": [],
    }
    return {
        "family.json": json.dumps(family(agents=root)),
        "prompts/helper.md": prompt,
        **extra,
    }


def merge(client, mode="append", resolutions=None):
    body = {"importId": "a" * 32, "parentId": "root", "mode": mode}
    return client.post(f"{URL}/merge", json={**body, "resolutions": resolutions or {}})


def preview(client, mode="append"):
    body = {"importId": "a" * 32, "parentId": "root", "mode": mode}
    return client.post(f"{URL}/merge/preview", json=body)


def mcps_of(client, agent="root") -> list:
    found = client.get(SHOWN).json()["family"]["agents"]
    if agent != "root":
        found = next(a for a in found["sub-agents"] if a["id"] == agent)
    return found["mcps"]


def test_an_added_agent_brings_its_server_folders(client, home, draft) -> None:
    make_import(
        home, helper_files([FILES, NOTION], **{"mcps/helper/code/server.py": "x"})
    )
    assert merge(client).status_code == 200
    assert mcps_of(client, "helper") == [FILES, NOTION]
    assert (home / "drafts" / NAME / "mcps" / "helper" / "code" / "server.py").is_file()


def test_a_server_that_needs_no_code_merges_with_no_folder(client, home, draft) -> None:
    make_import(home, helper_files([NOTION]))
    assert merge(client).status_code == 200
    assert not (home / "drafts" / NAME / "mcps").exists()


@pytest.fixture
def mine(client, home, draft) -> None:
    upload(client, files={"server.py": "mine"})
    set_mcps(client, [FILES])


def theirs(text="theirs", mcps=None) -> dict:
    return helper_files(
        mcps or [{**FILES, "id": "other"}],
        name="Root",
        prompt="You lead.",
        **{"mcps/helper/code/server.py": text},
    )


def test_a_folder_with_other_files_clashes_and_blocks_the_merge(
    client, home, mine
) -> None:
    make_import(home, theirs())
    conflicts = preview(client, "merge").json()["conflicts"]
    assert [(c["agentId"], c["mcpFolders"]) for c in conflicts] == [("root", ["code"])]
    r = merge(client, "merge")
    assert r.status_code == 409 and r.json()["error"]["code"] == "unresolved_conflicts"
    assert [m["id"] for m in mcps_of(client)] == ["files"]


def test_dropping_the_imported_folder_drops_its_servers_too(client, home, mine) -> None:
    make_import(home, theirs())
    r = merge(client, "merge", {"root": {"mcpFolders": {"code": {"drop": True}}}})
    assert r.status_code == 200
    assert [m["id"] for m in mcps_of(client)] == ["files"]
    assert (
        home / "drafts" / NAME / "mcps" / "root" / "code" / "server.py"
    ).read_text() == "mine"


def test_an_alias_keeps_both_folders_and_moves_only_the_imported_servers_cwd(
    client, home, mine
) -> None:
    make_import(home, theirs())
    r = merge(client, "merge", {"root": {"mcpFolders": {"code": {"alias": "code-2"}}}})
    assert r.status_code == 200
    assert [(m["id"], m["cwd"]) for m in mcps_of(client)] == [
        ("files", "code"),
        ("other", "code-2"),
    ]
    base = home / "drafts" / NAME / "mcps" / "root"
    assert (base / "code" / "server.py").read_text() == "mine"
    assert (base / "code-2" / "server.py").read_text() == "theirs"


def test_a_folder_that_differs_only_by_what_is_left_out_is_the_same(
    client, home, mine
) -> None:
    upload(client, files={"server.py": "x"})
    cache = home / "drafts" / NAME / "mcps" / "root" / "code" / "__pycache__"
    cache.mkdir()
    (cache / "x.pyc").write_bytes(b"cache")
    make_import(home, theirs("x"))
    assert preview(client, "merge").json()["conflicts"] == []
    assert merge(client, "merge").status_code == 200
    assert [m["id"] for m in mcps_of(client)] == ["files", "other"]


def test_the_same_server_twice_is_kept_once(client, home, mine) -> None:
    upload(client, files={"server.py": "x"})
    make_import(home, theirs("x", mcps=[FILES]))
    assert preview(client, "merge").json()["conflicts"] == []
    assert merge(client, "merge").status_code == 200
    assert [m["id"] for m in mcps_of(client)] == ["files"]


def test_a_server_id_with_other_settings_still_clashes_by_id(
    client, home, draft
) -> None:
    set_mcps(client, [NOTION])
    other = {**NOTION, "args": ["-y", "something-else"]}
    make_import(home, helper_files([other], name="Root", prompt="You lead."))
    conflicts = preview(client, "merge").json()["conflicts"]
    assert [(c["agentId"], c["mcps"]) for c in conflicts] == [("root", ["notion"])]
    r = merge(client, "merge", {"root": {"mcps": {"notion": {"alias": "notion-2"}}}})
    assert r.status_code == 200
    assert [m["id"] for m in mcps_of(client)] == ["notion", "notion-2"]
