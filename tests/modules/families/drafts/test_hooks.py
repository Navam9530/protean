"""The hooks of an agent: the schema, the folder each runs in (hooks/<agent>/<cwd>/), the values,
saving, importing, revealing and merging."""

import json

import httpx2
import httpx2_respx
import pytest
from helpers import env_values, family, good_files, make_import, make_zip, parse_events

from protean.core import profile

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
HOOK = {
    "id": "notify",
    "event": "turnEnd",
    "action": "python3 run.py",
    "cwd": "notify",
}
PING = {"id": "ping", "event": "agentEnd", "action": "echo done"}  # no folder


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def draft(client) -> None:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})


def upload_folder(client, cwd="notify", files=None, agent="root", url=URL):
    files = files or {"run.py": "print(1)"}
    parts = [("files", (f"{cwd}/{p}", t.encode())) for p, t in files.items()]
    return client.put(f"{url}/agents/{agent}/hooks/{cwd}", files=parts)


def set_hooks(client, hooks, secrets=None, agent="root") -> None:
    """Give the draft's agent these hooks (the draft's root is `root`; a sub-agent is added)."""
    doc = client.get(SHOWN).json()
    root = doc["family"]["agents"]
    if agent == "root":
        root["hooks"] = hooks
    else:
        child = {
            "id": agent,
            "name": agent,
            "description": "An agent.",
            "mcps": [],
            "skills": [],
            "sub-agents": [],
        }
        root["sub-agents"] = [{**child, "hooks": hooks}]
        doc["prompts"][agent] = "You help."
    doc["prompts"]["root"] = "You lead."  # a blank draft has none yet
    if secrets is not None:
        doc["secrets"] = secrets
    assert client.put(URL, json=doc).status_code == 200


def save(client) -> list:
    r = client.post(f"{URL}/save", json={})
    return parse_events(r.text)


def stage_states(events) -> dict:
    return {d["id"]: d["state"] for e, d in events if e == "stage"}


def family_with(hooks, agent_hooks=None) -> dict:
    """The helper family: the root agent `lead` has `hooks`, and its sub-agent `reviewer`
    `agent_hooks`."""
    fam = family()
    fam["agents"]["hooks"] = hooks
    if agent_hooks is not None:
        fam["agents"]["sub-agents"][0]["hooks"] = agent_hooks
    return fam


def import_family(client, home, hooks, files: dict | None = None, agent_hooks=None):
    files = {
        **good_files(),
        "family.json": json.dumps(family_with(hooks, agent_hooks)),
        **(files or {}),
    }
    make_import(home, files)
    return client.post(
        "/api/drafts",
        json={"kind": "import", "importId": "a" * 32, "owner": "me", "repo": "my-crew"},
    )


# ---- schema -------------------------------------------------------------------------------


def without(hook: dict, key: str) -> dict:
    return {k: v for k, v in hook.items() if k != key}


@pytest.mark.parametrize(
    ("hooks", "message"),
    [
        ([{**HOOK, "event": "nope"}], "unknown event"),
        ([{**HOOK, "event": "chatStart"}], "unknown event"),  # it is agentStart now
        ([{**HOOK, "id": "Bad Id"}], "lowercase"),
        ([{**HOOK, "cwd": "../x"}], "lowercase"),
        ([{**HOOK, "env": ["1BAD"]}], "environment"),
        ([{**HOOK, "action": "  "}], "not empty"),
        ([without(HOOK, "action")], "action"),
        ([without(HOOK, "id")], "id"),
        ([{**HOOK, "shell": "bash"}], "shell"),
        ([HOOK, {**HOOK, "id": "other"}], "same event, command and folder twice"),
        ([HOOK, {**HOOK, "event": "turnStart"}], "two hooks share the id “notify”"),
    ],
)
def test_bad_hooks_make_an_invalid_family(client, home, hooks, message) -> None:
    r = import_family(client, home, hooks)
    assert r.status_code == 422 and message in r.json()["error"]["message"]


def test_the_same_command_for_two_events_is_valid(client, home) -> None:
    hooks = [HOOK, {**HOOK, "id": "notify-start", "event": "turnStart"}]
    files = {"hooks/lead/notify/run.py": "x"}
    assert import_family(client, home, hooks, files).status_code == 201


def test_a_hook_needs_no_folder_and_may_still_have_env(client, home) -> None:
    hooks = [{**PING, "env": ["HOOK_URL"]}]
    assert import_family(client, home, hooks).status_code == 201


def test_a_hook_id_only_has_to_be_unique_within_its_agent(client, home) -> None:
    files = {"hooks/lead/notify/run.py": "x", "hooks/reviewer/notify/run.py": "y"}
    r = import_family(client, home, [HOOK], files, agent_hooks=[HOOK])
    assert r.status_code == 201
    assert (home / "drafts" / NAME / "hooks" / "reviewer" / "notify").is_dir()


def test_hooks_are_listed_under_their_agent_not_at_the_top_of_family_json(
    client, home, draft
) -> None:
    set_hooks(client, [PING])
    doc = json.loads((home / "drafts" / NAME / "family.json").read_text())
    assert "hooks" not in doc and doc["agents"]["hooks"] == [PING]


# ---- upload and autosave --------------------------------------------------------------------


def test_a_hook_folder_is_stored_under_its_agent_and_checks_nothing(
    client, home, draft
) -> None:
    r = upload_folder(client, files={"anything.txt": "x", "sub/b.bin": "y"})
    assert r.status_code == 200 and r.json()["files"] == 2
    base = home / "drafts" / NAME / "hooks" / "root" / "notify"
    assert (base / "anything.txt").is_file() and (base / "sub" / "b.bin").is_file()


def test_uploading_a_hook_folder_again_replaces_it(client, home, draft) -> None:
    upload_folder(client, files={"old.py": "x"})
    upload_folder(client, files={"new.py": "y"})
    base = home / "drafts" / NAME / "hooks" / "root"
    assert [p.name for p in (base / "notify").iterdir()] == ["new.py"]
    assert [p.name for p in base.iterdir()] == ["notify"]


def test_an_upload_needs_files_and_a_valid_folder_name(client, home, draft) -> None:
    assert client.put(f"{URL}/agents/root/hooks/notify", files=[]).status_code == 422
    assert upload_folder(client, cwd="Bad_Id").status_code == 422


@pytest.mark.parametrize(
    "hook",
    [
        {**HOOK, "cwd": "../../x"},
        {**HOOK, "id": "../x"},
        {**HOOK, "id": ""},
        without(HOOK, "id"),
    ],
)
def test_autosave_refuses_an_unsafe_hook_id_or_folder(
    client, home, draft, hook
) -> None:
    doc = client.get(SHOWN).json()
    doc["family"]["agents"]["hooks"] = [hook]
    r = client.put(URL, json=doc)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_draft"


def test_autosave_accepts_a_hook_whose_folder_is_not_chosen_yet(
    client, home, draft
) -> None:
    doc = client.get(SHOWN).json()
    doc["family"]["agents"]["hooks"] = [{**HOOK, "cwd": ""}, {**PING, "action": ""}]
    assert client.put(URL, json=doc).status_code == 200


# ---- save -----------------------------------------------------------------------------------


def test_save_copies_only_the_folders_hooks_run_in(client, home, draft) -> None:
    upload_folder(client, "notify")
    upload_folder(client, "stray")
    set_hooks(client, [HOOK, PING])
    events = save(client)
    assert events[-1][0] == "done"
    assert list(stage_states(events)) == [
        "schema",
        "agents",
        "keys",
        "configuration",
        "readiness",
        "tools",
        "workspace",
        "promote",
    ]
    assert any("hooks/root/stray/" in d["message"] for e, d in events if e == "warning")
    saved = home / "families" / NAME
    assert (saved / "hooks" / "root" / "notify" / "run.py").is_file()
    assert not (saved / "hooks" / "root" / "stray").exists()
    agents = json.loads((saved / "family.json").read_text())["agents"]
    assert agents["hooks"] == [HOOK, PING]


def test_a_hook_with_no_folder_needs_nothing_to_save(client, home, draft) -> None:
    set_hooks(client, [PING])
    assert save(client)[-1][0] == "done"
    assert not (home / "families" / NAME / "hooks").exists()


def test_the_hooks_of_a_sub_agent_save_under_that_agent(client, home, draft) -> None:
    upload_folder(client, agent="helper")
    set_hooks(client, [HOOK], agent="helper")
    assert save(client)[-1][0] == "done"
    saved = home / "families" / NAME
    assert (saved / "hooks" / "helper" / "notify" / "run.py").is_file()
    assert not (saved / "hooks" / "root").exists()


def test_a_missing_hook_folder_fails_the_agents_stage(client, home, draft) -> None:
    set_hooks(client, [HOOK])
    events = save(client)
    assert events[-1][0] == "error"
    assert "hooks/root/notify/" in events[-1][1]["message"]
    assert stage_states(events)["agents"] == "error"
    failed = {
        "id": "root",
        "check": "hooks",
        "state": "error",
        "message": "hooks/root/notify/",
    }
    assert ("check", failed) in events


def test_the_same_command_for_two_events_is_only_a_warning(client, home, draft) -> None:
    upload_folder(client)
    set_hooks(client, [HOOK, {**HOOK, "id": "notify-start", "event": "turnStart"}])
    events = save(client)
    assert events[-1][0] == "done"
    messages = [d["message"] for e, d in events if e == "warning"]
    assert any("same command" in m and "“notify-start”" in m for m in messages)
    assert any("of “root”" in m for m in messages)
    assert stage_states(events)["agents"] == "warning"


def test_two_commands_in_one_folder_are_not_a_warning(client, home, draft) -> None:
    upload_folder(client, files={"a.py": "x", "b.py": "y"})
    other = {**HOOK, "id": "guard", "event": "preToolUse", "action": "python3 b.py"}
    set_hooks(client, [{**HOOK, "action": "python3 a.py"}, other])
    events = save(client)
    assert events[-1][0] == "done"
    assert stage_states(events)["agents"] == "done"


def test_editing_a_saved_family_keeps_its_hook_folders(client, home, draft) -> None:
    upload_folder(client)
    set_hooks(client, [HOOK])
    save(client)
    client.post("/api/drafts", json={"kind": "family", "name": NAME})
    assert (home / "drafts" / NAME / "hooks" / "root" / "notify" / "run.py").is_file()


# ---- values ---------------------------------------------------------------------------------


def test_a_hook_without_its_values_blocks_save(client, home, draft) -> None:
    upload_folder(client)
    set_hooks(client, [{**HOOK, "env": ["API_KEY"]}])
    events = save(client)
    assert events[-1][0] == "error"
    assert "1 value is not set" in events[-1][1]["message"]
    assert events[-1][1]["issues"] == [
        {
            "severity": "error",
            "message": "API_KEY needs a value.",
            "kind": "hook",
            "agentId": "root",
            "itemId": "notify",
            "field": "env",
            "name": "API_KEY",
        }
    ]


def test_hook_values_live_in_the_keys_folder_and_follow_a_save(
    client, home, draft
) -> None:
    upload_folder(client)
    set_hooks(
        client,
        [{**HOOK, "env": ["API_KEY"]}],
        {"hooks": {"root": {"notify": {"API_KEY": "s3cret"}}}},
    )
    key = home / "keys" / "drafts" / NAME / "hooks" / "root" / "notify.json"
    assert json.loads(key.read_text()) == {"API_KEY": "s3cret"}
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    got = client.get(SHOWN)
    assert got.json()["stored"]["hooks"] == {"root": {"notify": ["API_KEY"]}}
    assert "s3cret" not in got.text
    asked = env_values(client, f"/api/families/{NAME}/agents/root/hooks/notify/values")
    assert asked == {"API_KEY": "s3cret"}
    assert "s3cret" not in (home / "drafts" / NAME / "family.json").read_text()
    assert save(client)[-1][0] == "done"
    saved_key = home / "keys" / "families" / NAME / "hooks" / "root" / "notify.json"
    assert json.loads(saved_key.read_text()) == {"API_KEY": "s3cret"}
    assert not key.exists()


def test_a_hook_with_no_folder_has_values_too(client, home, draft) -> None:
    set_hooks(
        client,
        [{**PING, "env": ["HOOK_URL"]}],
        {"hooks": {"root": {"ping": {"HOOK_URL": "https://x"}}}},
    )
    key = home / "keys" / "drafts" / NAME / "hooks" / "root" / "ping.json"
    assert json.loads(key.read_text()) == {"HOOK_URL": "https://x"}
    assert save(client)[-1][0] == "done"


def test_hooks_sharing_a_folder_keep_their_values_apart(client, home, draft) -> None:
    upload_folder(client)
    second = {**HOOK, "id": "guard", "event": "preToolUse", "action": "python3 g.py"}
    hooks = [{**HOOK, "env": ["A"]}, {**second, "env": ["B"]}]
    secrets = {"hooks": {"root": {"notify": {"A": "1", "X": "9"}, "guard": {"B": "2"}}}}
    set_hooks(client, hooks, secrets)
    base = home / "keys" / "drafts" / NAME / "hooks" / "root"
    assert json.loads((base / "notify.json").read_text()) == {"A": "1"}  # X: not listed
    assert json.loads((base / "guard.json").read_text()) == {"B": "2"}


def test_two_agents_with_one_hook_id_keep_their_values_apart(
    client, home, draft
) -> None:
    doc = client.get(SHOWN).json()
    child = {
        "id": "helper",
        "name": "helper",
        "description": "Coordinates the family and delegates work to sub-agents.",
        "mcps": [],
        "skills": [],
        "sub-agents": [],
    }
    ping = {**PING, "env": ["A"]}
    doc["family"]["agents"]["hooks"] = [ping]
    doc["family"]["agents"]["sub-agents"] = [{**child, "hooks": [ping]}]
    doc["prompts"] = {"root": "x", "helper": "y"}
    doc["secrets"] = {
        "hooks": {"root": {"ping": {"A": "1"}}, "helper": {"ping": {"A": "2"}}}
    }
    assert client.put(URL, json=doc).status_code == 200
    base = home / "keys" / "drafts" / NAME / "hooks"
    assert json.loads((base / "root" / "ping.json").read_text()) == {"A": "1"}
    assert json.loads((base / "helper" / "ping.json").read_text()) == {"A": "2"}


def test_removing_a_hook_deletes_its_values(client, home, draft) -> None:
    set_hooks(
        client, [{**PING, "env": ["A"]}], {"hooks": {"root": {"ping": {"A": "1"}}}}
    )
    set_hooks(client, [], {})
    assert not (home / "keys" / "drafts" / NAME).exists()


# ---- import ---------------------------------------------------------------------------------


def do_import(client, files):
    with httpx2_respx.mock as m:
        m.get("https://api.github.com/repos/me/code-crew/zipball").mock(
            return_value=httpx2.Response(200, content=make_zip(files))
        )
        r = client.post("/api/imports/github/me/code-crew")
    return parse_events(r.text)


def test_import_checks_each_agents_hooks_and_warns(client, home) -> None:
    hooks = [HOOK, {**HOOK, "id": "notify-start", "event": "turnStart"}]
    files = good_files(
        **{
            "family.json": json.dumps(family_with(hooks)),
            "hooks/lead/notify/run.py": "x",
            "hooks/lead/other/run.py": "x",
        }
    )
    events = do_import(client, files)
    assert events[-1][0] == "done"
    assert stage_states(events)["agents"] == "warning"
    messages = [d["message"] for e, d in events if e == "warning"]
    assert any("same command" in m for m in messages)
    assert any("hooks/lead/other/" in m for m in messages)
    assert ("check", {"id": "lead", "check": "hooks", "state": "ok"}) in events


def test_import_with_a_missing_hook_folder_fails(client, home) -> None:
    files = good_files(**{"family.json": json.dumps(family_with([HOOK]))})
    events = do_import(client, files)
    assert events[-1][0] == "error" and "hooks/lead/notify/" in events[-1][1]["message"]


def test_creating_a_draft_from_an_import_brings_its_hook_folders(client, home) -> None:
    r = import_family(client, home, [HOOK], {"hooks/lead/notify/run.py": "x"})
    assert r.status_code == 201
    assert (home / "drafts" / NAME / "hooks" / "lead" / "notify" / "run.py").is_file()


def test_the_old_family_level_hooks_key_is_refused(client, home) -> None:
    fam = family()
    fam["hooks"] = [PING]
    make_import(home, {**good_files(), "family.json": json.dumps(fam)})
    r = client.post(
        "/api/drafts",
        json={"kind": "import", "importId": "a" * 32, "owner": "me", "repo": "my-crew"},
    )
    assert r.status_code == 422 and "hooks" in r.json()["error"]["message"]


# ---- reveal ---------------------------------------------------------------------------------


@pytest.fixture
def opened(monkeypatch) -> list:
    from protean.modules.items import reveal as service

    calls: list = []
    monkeypatch.setattr(service, "open_folder", calls.append)
    return calls


def test_a_hook_folder_is_opened(client, home, draft, opened) -> None:
    upload_folder(client)
    body = {
        "scope": "draft",
        "name": NAME,
        "kind": "hooks",
        "agentId": "root",
        "itemId": "notify",
    }
    assert (
        client.post(
            f"/api/families/{NAME}/reveal",
            json={k: v for k, v in body.items() if k not in ("scope", "name")},
        ).status_code
        == 204
    )
    assert opened == [home / "drafts" / NAME / "hooks" / "root" / "notify"]


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "hooks", "itemId": "notify"},
        {"kind": "hooks", "agentId": "root"},
        {"kind": "hooks"},
        {"kind": "skills", "itemId": "x"},
        {"itemId": "x"},
    ],
)
def test_reveal_refuses_a_wrong_mix_of_kind_and_ids(client, opened, extra) -> None:
    body = {"scope": "draft", "name": NAME, **extra}
    assert (
        client.post(
            f"/api/families/{NAME}/reveal",
            json={k: v for k, v in body.items() if k not in ("scope", "name")},
        ).status_code
        == 422
        and opened == []
    )


# ---- merge ----------------------------------------------------------------------------------


def helper_files(hooks, name="helper", prompt="You help.", **extra) -> dict:
    """An import whose root agent is `helper`, with these hooks."""
    root = {
        "id": "helper",
        "name": name,
        "description": "Coordinates the family and delegates work to sub-agents.",
        "mcps": [],
        "skills": [],
        "hooks": hooks,
        "sub-agents": [],
    }
    return {
        "family.json": json.dumps(family(agents=root)),
        "prompts/helper.md": prompt,
        **extra,
    }


def preview(client, import_id, mode="append"):
    body = {"importId": import_id, "parentId": "root", "mode": mode}
    return client.post(f"{URL}/merge/preview", json=body)


def merge(client, import_id, folders=None, mode="append"):
    """`folders`: the answers for clashing hook folders of the draft's root, by folder name."""
    body = {"importId": import_id, "parentId": "root", "mode": mode}
    resolutions = {"root": {"hookFolders": folders}} if folders else {}
    return client.post(f"{URL}/merge", json={**body, "resolutions": resolutions})


def hooks_of(client, agent="root") -> list:
    found = client.get(SHOWN).json()["family"]["agents"]
    if agent != "root":
        found = next(a for a in found["sub-agents"] if a["id"] == agent)
    return found.get("hooks", [])


def test_an_added_agent_brings_its_hooks_and_folders(client, home, draft) -> None:
    hooks = [{**HOOK, "env": ["A"]}, PING]
    make_import(home, helper_files(hooks, **{"hooks/helper/notify/run.py": "x"}))
    assert merge(client, "a" * 32).status_code == 200
    assert hooks_of(client, "helper") == hooks
    assert hooks_of(client) == []  # the draft's own agent got none
    assert (
        home / "drafts" / NAME / "hooks" / "helper" / "notify" / "run.py"
    ).read_text() == "x"
    assert not (home / "imports" / ("a" * 32)).exists()


def test_a_renamed_agent_takes_its_hook_folders_with_it(client, home, draft) -> None:
    root = {
        "id": "root",
        "name": "boss",
        "description": "An agent.",
        "mcps": [],
        "skills": [],
        "hooks": [HOOK],
        "sub-agents": [],
    }
    files = {
        "family.json": json.dumps(family(agents=root)),
        "prompts/root.md": "x",
        "hooks/root/notify/run.py": "x",
    }
    make_import(home, files)
    assert merge(client, "a" * 32).status_code == 200
    assert (home / "drafts" / NAME / "hooks" / "root-2" / "notify" / "run.py").is_file()
    assert hooks_of(client, "root-2") == [HOOK]


def test_merged_into_an_agent_the_hooks_join_that_agents(client, home, draft) -> None:
    files = helper_files([HOOK], name="Root", **{"hooks/helper/notify/run.py": "x"})
    make_import(home, files)  # same name as the draft's root: nothing clashes
    assert merge(client, "a" * 32, mode="merge").status_code == 200
    assert hooks_of(client) == [HOOK]
    assert (home / "drafts" / NAME / "hooks" / "root" / "notify" / "run.py").is_file()


def test_an_import_without_hooks_adds_none(client, home, draft) -> None:
    make_import(home, helper_files([]))
    merge(client, "a" * 32)
    assert hooks_of(client, "helper") == []


@pytest.fixture
def mine(client, home, draft) -> None:
    """The draft's root has the hook `notify` with a folder of its own."""
    upload_folder(client, files={"run.py": "mine"})
    set_hooks(client, [HOOK])


def theirs(hooks, text="theirs") -> dict:
    return helper_files(
        hooks, name="Root", prompt="You lead.", **{"hooks/helper/notify/run.py": text}
    )


START = {**HOOK, "id": "start", "event": "turnStart"}


def test_the_same_hook_is_kept_once_with_its_env_names_joined(
    client, home, mine
) -> None:
    set_hooks(client, [{**HOOK, "env": ["A"]}])
    hooks = [{**HOOK, "id": "notify-copy", "env": ["B", "A"]}, START]
    make_import(home, theirs(hooks, text="mine"))
    p = preview(client, "a" * 32, mode="merge").json()
    assert p["conflicts"] == []
    assert merge(client, "a" * 32, mode="merge").status_code == 200
    assert hooks_of(client) == [{**HOOK, "env": ["A", "B"]}, START]


def test_a_hook_id_the_agent_already_uses_gets_a_free_one(client, home, draft) -> None:
    set_hooks(client, [PING])
    other = {**PING, "event": "turnEnd", "action": "echo hi"}
    make_import(home, theirs([other]))
    p = preview(client, "a" * 32, mode="merge").json()
    assert any("“ping” of “root” is now “ping-2”" in w for w in p["warnings"])
    assert merge(client, "a" * 32, mode="merge").status_code == 200
    assert hooks_of(client) == [PING, {**other, "id": "ping-2"}]


def test_a_folder_with_other_files_clashes_and_blocks_the_merge(
    client, home, mine
) -> None:
    make_import(home, theirs([START]))
    conflicts = preview(client, "a" * 32, mode="merge").json()["conflicts"]
    assert [(c["agentId"], c["hookFolders"]) for c in conflicts] == [
        ("root", ["notify"])
    ]
    r = merge(client, "a" * 32, mode="merge")
    assert r.status_code == 409 and r.json()["error"]["code"] == "unresolved_conflicts"
    assert hooks_of(client) == [HOOK]
    assert (home / "imports" / ("a" * 32)).exists()


def test_dropping_the_imported_folder_drops_its_hooks_too(client, home, mine) -> None:
    make_import(home, theirs([START]))
    r = merge(client, "a" * 32, {"notify": {"drop": True}}, mode="merge")
    assert r.status_code == 200
    assert hooks_of(client) == [HOOK]
    folder = home / "drafts" / NAME / "hooks" / "root" / "notify"
    assert (folder / "run.py").read_text() == "mine"


def test_an_alias_keeps_both_folders_and_moves_only_the_imported_hooks_cwd(
    client, home, mine
) -> None:
    make_import(home, theirs([START]))
    r = merge(client, "a" * 32, {"notify": {"alias": "notify-2"}}, mode="merge")
    assert r.status_code == 200
    assert hooks_of(client) == [HOOK, {**START, "cwd": "notify-2"}]
    base = home / "drafts" / NAME / "hooks" / "root"
    assert (base / "notify" / "run.py").read_text() == "mine"
    assert (base / "notify-2" / "run.py").read_text() == "theirs"


def test_an_alias_already_in_use_is_refused(client, home, mine) -> None:
    make_import(home, theirs([START]))
    r = merge(client, "a" * 32, {"notify": {"alias": "notify"}}, mode="merge")
    assert r.status_code == 422 and "already used" in r.json()["error"]["message"]


def test_a_folder_that_differs_only_by_what_is_left_out_is_the_same(
    client, home, mine
) -> None:
    upload_folder(client, files={"run.py": "x"})
    cache = home / "drafts" / NAME / "hooks" / "root" / "notify" / "__pycache__"
    cache.mkdir()
    (cache / "run.pyc").write_bytes(b"cache")
    make_import(home, theirs([START], text="x"))
    assert preview(client, "a" * 32, mode="merge").json()["conflicts"] == []
    assert merge(client, "a" * 32, mode="merge").status_code == 200


def test_a_renamed_agent_and_a_shared_command_are_flagged(client, home, draft) -> None:
    root = {
        "id": "root",
        "name": "boss",
        "description": "An agent.",
        "mcps": [],
        "skills": [],
        "sub-agents": [],
    }
    root["hooks"] = [HOOK, {**HOOK, "id": "notify-start", "event": "turnStart"}]
    files: dict = {
        "family.json": json.dumps(family(agents=root)),
        "prompts/root.md": "x",
        "hooks/root/notify/run.py": "x",
    }
    make_import(home, files)
    p = preview(client, "a" * 32).json()
    assert p["renamed"] == {"root": "root-2"}
    assert any("root → root-2" in w for w in p["warnings"])
    assert any("same command" in w for w in p["warnings"])


def test_no_rename_warning_without_hooks(client, home, draft) -> None:
    root = {
        "id": "root",
        "name": "boss",
        "description": "An agent.",
        "mcps": [],
        "skills": [],
        "sub-agents": [],
    }
    files: dict = {
        "family.json": json.dumps(family(agents=root)),
        "prompts/root.md": "x",
    }
    make_import(home, files)
    assert preview(client, "a" * 32).json()["warnings"] == []
