import json

import httpx
import pytest
import respx
from helpers import family, good_files, make_import, make_zip, parse_events

from protean.identity import profile

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
HOOK = {
    "id": "notify",
    "event": "turnEnd",
    "action": "python3 run.py",
    "cwd": "notify",
}
PING = {"id": "ping", "event": "chatEnd", "action": "echo done"}  # no folder


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def draft(client) -> None:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})


def upload_folder(client, cwd="notify", files=None, url=URL):
    files = files or {"run.py": "print(1)"}
    parts = [("files", (f"{cwd}/{p}", t.encode())) for p, t in files.items()]
    return client.put(f"{url}/hooks/{cwd}", files=parts)


def set_hooks(client, hooks, secrets=None) -> None:
    doc = client.get(URL).json()
    doc["family"]["hooks"] = hooks
    doc["prompts"] = {"root": "You lead."}  # a blank draft has none yet
    if secrets is not None:
        doc["secrets"] = secrets
    assert client.put(URL, json=doc).status_code == 200


def save(client) -> list:
    r = client.post(f"{URL}/save", json={})
    return parse_events(r.text)


def stage_states(events) -> dict:
    return {d["id"]: d["state"] for e, d in events if e == "stage"}


def import_family(client, home, hooks, files: dict | None = None):
    files = {
        **good_files(),
        "family.json": json.dumps(family(hooks=hooks)),
        **(files or {}),
    }
    make_import(home, files)
    r = client.post(
        "/api/drafts",
        json={"kind": "import", "importId": "a" * 32, "owner": "me", "repo": "my-crew"},
    )
    return r


# ---- schema -------------------------------------------------------------------------------


def without(hook: dict, key: str) -> dict:
    return {k: v for k, v in hook.items() if k != key}


@pytest.mark.parametrize(
    ("hooks", "message"),
    [
        ([{**HOOK, "event": "nope"}], "unknown event"),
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
    assert import_family(client, home, hooks).status_code == 201


def test_a_hook_needs_no_folder_and_may_still_have_env(client, home) -> None:
    hooks = [{**PING, "env": ["HOOK_URL"]}]
    assert import_family(client, home, hooks).status_code == 201


def test_a_family_without_hooks_keeps_its_family_json_free_of_the_key(
    client, home, draft
) -> None:
    assert "hooks" not in json.loads(
        (home / "drafts" / NAME / "family.json").read_text()
    )


# ---- upload and autosave --------------------------------------------------------------------


def test_a_hook_folder_is_stored_at_family_level_and_checks_nothing(
    client, home, draft
) -> None:
    r = upload_folder(client, files={"anything.txt": "x", "sub/b.bin": "y"})
    assert r.status_code == 200 and r.json() == {"files": 2}
    base = home / "drafts" / NAME / "hooks" / "notify"
    assert (base / "anything.txt").is_file() and (base / "sub" / "b.bin").is_file()


def test_uploading_a_hook_folder_again_replaces_it(client, home, draft) -> None:
    upload_folder(client, files={"old.py": "x"})
    upload_folder(client, files={"new.py": "y"})
    base = home / "drafts" / NAME / "hooks"
    assert [p.name for p in (base / "notify").iterdir()] == ["new.py"]
    assert [p.name for p in base.iterdir()] == ["notify"]


def test_an_upload_needs_files_and_a_valid_folder_name(client, home, draft) -> None:
    assert client.put(f"{URL}/hooks/notify", files=[]).status_code == 422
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
    doc = client.get(URL).json()
    doc["family"]["hooks"] = [hook]
    r = client.put(URL, json=doc)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_draft"


def test_autosave_accepts_a_hook_whose_folder_is_not_chosen_yet(
    client, home, draft
) -> None:
    doc = client.get(URL).json()
    doc["family"]["hooks"] = [{**HOOK, "cwd": ""}, {**PING, "action": ""}]
    assert client.put(URL, json=doc).status_code == 200


# ---- save -----------------------------------------------------------------------------------


def test_save_has_a_hooks_stage_and_copies_only_the_folders_hooks_run_in(
    client, home, draft
) -> None:
    upload_folder(client, "notify")
    upload_folder(client, "stray")
    set_hooks(client, [HOOK, PING])
    events = save(client)
    assert events[-1][0] == "done"
    assert list(stage_states(events)) == [
        "schema",
        "agents",
        "hooks",
        "keys",
        "workspace",
        "promote",
    ]
    assert any("hooks/stray/" in d["message"] for e, d in events if e == "warning")
    saved = home / "families" / NAME
    assert (saved / "hooks" / "notify" / "run.py").is_file()
    assert not (saved / "hooks" / "stray").exists()
    assert json.loads((saved / "family.json").read_text())["hooks"] == [HOOK, PING]


def test_a_hook_with_no_folder_needs_nothing_to_save(client, home, draft) -> None:
    set_hooks(client, [PING])
    assert save(client)[-1][0] == "done"
    assert not (home / "families" / NAME / "hooks").exists()


def test_a_missing_hook_folder_fails_the_hooks_stage(client, home, draft) -> None:
    set_hooks(client, [HOOK])
    events = save(client)
    assert events[-1][0] == "error"
    assert "hooks/notify/" in events[-1][1]["message"]
    assert stage_states(events)["hooks"] == "error"
    assert (
        "hook",
        {"id": "notify", "state": "error", "message": "Missing: hooks/notify/"},
    ) in events


def test_the_same_command_for_two_events_is_only_a_warning(client, home, draft) -> None:
    upload_folder(client)
    set_hooks(client, [HOOK, {**HOOK, "id": "notify-start", "event": "turnStart"}])
    events = save(client)
    assert events[-1][0] == "done"
    messages = [d["message"] for e, d in events if e == "warning"]
    assert any("same command" in m and "“notify-start”" in m for m in messages)
    assert stage_states(events)["hooks"] == "warning"


def test_two_commands_in_one_folder_are_not_a_warning(client, home, draft) -> None:
    upload_folder(client, files={"a.py": "x", "b.py": "y"})
    other = {**HOOK, "id": "guard", "event": "preToolUse", "action": "python3 b.py"}
    set_hooks(client, [{**HOOK, "action": "python3 a.py"}, other])
    events = save(client)
    assert events[-1][0] == "done"
    assert stage_states(events)["hooks"] == "done"


def test_editing_a_saved_family_keeps_its_hook_folders(client, home, draft) -> None:
    upload_folder(client)
    set_hooks(client, [HOOK])
    save(client)
    client.post("/api/drafts", json={"kind": "family", "name": NAME})
    assert (home / "drafts" / NAME / "hooks" / "notify" / "run.py").is_file()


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
        {"hooks": {"notify": {"API_KEY": "s3cret"}}},
    )
    key = home / "keys" / "drafts" / NAME / "hooks" / "notify.json"
    assert json.loads(key.read_text()) == {"API_KEY": "s3cret"}
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert client.get(URL).json()["secrets"]["hooks"] == {
        "notify": {"API_KEY": "s3cret"}
    }
    assert "s3cret" not in (home / "drafts" / NAME / "family.json").read_text()
    assert save(client)[-1][0] == "done"
    saved_key = home / "keys" / "families" / NAME / "hooks" / "notify.json"
    assert json.loads(saved_key.read_text()) == {"API_KEY": "s3cret"}
    assert not key.exists()


def test_a_hook_with_no_folder_has_values_too(client, home, draft) -> None:
    set_hooks(
        client,
        [{**PING, "env": ["HOOK_URL"]}],
        {"hooks": {"ping": {"HOOK_URL": "https://x"}}},
    )
    key = home / "keys" / "drafts" / NAME / "hooks" / "ping.json"
    assert json.loads(key.read_text()) == {"HOOK_URL": "https://x"}
    assert save(client)[-1][0] == "done"


def test_hooks_sharing_a_folder_keep_their_values_apart(client, home, draft) -> None:
    upload_folder(client)
    second = {**HOOK, "id": "guard", "event": "preToolUse", "action": "python3 g.py"}
    hooks = [{**HOOK, "env": ["A"]}, {**second, "env": ["B"]}]
    secrets = {"hooks": {"notify": {"A": "1", "X": "9"}, "guard": {"B": "2"}}}
    set_hooks(client, hooks, secrets)
    base = home / "keys" / "drafts" / NAME / "hooks"
    assert json.loads((base / "notify.json").read_text()) == {
        "A": "1"
    }  # X is not listed
    assert json.loads((base / "guard.json").read_text()) == {"B": "2"}


def test_removing_a_hook_deletes_its_values(client, home, draft) -> None:
    set_hooks(client, [{**PING, "env": ["A"]}], {"hooks": {"ping": {"A": "1"}}})
    set_hooks(client, [], {})
    assert not (home / "keys" / "drafts" / NAME).exists()


# ---- import ---------------------------------------------------------------------------------


def do_import(client, files):
    with respx.mock as m:
        m.get("https://api.github.com/repos/me/code-crew/zipball").mock(
            return_value=httpx.Response(200, content=make_zip(files))
        )
        r = client.post("/api/imports/github/me/code-crew")
    return parse_events(r.text)


def test_import_runs_the_hooks_stage_and_warns(client, home) -> None:
    files = good_files(
        **{
            "family.json": json.dumps(
                family(
                    hooks=[HOOK, {**HOOK, "id": "notify-start", "event": "turnStart"}]
                )
            ),
            "hooks/notify/run.py": "x",
            "hooks/other/run.py": "x",
        }
    )
    events = do_import(client, files)
    assert events[-1][0] == "done"
    assert stage_states(events)["hooks"] == "warning"
    messages = [d["message"] for e, d in events if e == "warning"]
    assert any("same command" in m for m in messages)
    assert any("hooks/other/" in m for m in messages)
    assert ("hook", {"id": "notify", "state": "ok"}) in events


def test_import_with_a_missing_hook_folder_fails(client, home) -> None:
    files = good_files(**{"family.json": json.dumps(family(hooks=[HOOK]))})
    events = do_import(client, files)
    assert events[-1][0] == "error" and "hooks/notify/" in events[-1][1]["message"]


def test_creating_a_draft_from_an_import_brings_its_hook_folders(client, home) -> None:
    r = import_family(client, home, [HOOK], {"hooks/notify/run.py": "x"})
    assert r.status_code == 201
    assert (home / "drafts" / NAME / "hooks" / "notify" / "run.py").is_file()


# ---- reveal ---------------------------------------------------------------------------------


@pytest.fixture
def opened(monkeypatch) -> list:
    from protean.modules.reveal import service

    calls: list = []
    monkeypatch.setattr(service, "open_folder", calls.append)
    return calls


def test_a_hook_folder_is_opened(client, home, draft, opened) -> None:
    upload_folder(client)
    body = {"scope": "draft", "name": NAME, "kind": "hooks", "itemId": "notify"}
    assert client.post("/api/reveal", json=body).status_code == 204
    assert opened == [home / "drafts" / NAME / "hooks" / "notify"]


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "hooks", "agentId": "root", "itemId": "notify"},
        {"kind": "hooks"},
        {"kind": "skills", "itemId": "x"},
        {"itemId": "x"},
    ],
)
def test_reveal_refuses_a_wrong_mix_of_kind_and_ids(client, opened, extra) -> None:
    body = {"scope": "draft", "name": NAME, **extra}
    assert client.post("/api/reveal", json=body).status_code == 422 and opened == []


# ---- merge ----------------------------------------------------------------------------------


def helper_files(hooks, name="helper", **extra) -> dict:
    root = {
        "id": "helper",
        "name": name,
        "mcps": [],
        "skills": [],
        "sub-agents": [],
    }
    return {
        "family.json": json.dumps(family(agents=root, hooks=hooks)),
        "prompts/helper.md": "You help.",
        **extra,
    }


def preview(client, import_id, mode="append"):
    body = {"importId": import_id, "parentId": "root", "mode": mode}
    return client.post(f"{URL}/merge/preview", json=body)


def merge(client, import_id, folders=None, mode="append"):
    body = {"importId": import_id, "parentId": "root", "mode": mode}
    return client.post(f"{URL}/merge", json={**body, "hooks": folders or {}})


def hooks_of(client) -> list:
    return client.get(URL).json()["family"].get("hooks", [])


def test_the_imports_hooks_and_folders_join_the_draft(client, home, draft) -> None:
    hooks = [{**HOOK, "env": ["A"]}, PING]
    make_import(home, helper_files(hooks, **{"hooks/notify/run.py": "x"}))
    r = merge(client, "a" * 32)
    assert r.status_code == 200
    assert hooks_of(client) == hooks
    assert (home / "drafts" / NAME / "hooks" / "notify" / "run.py").read_text() == "x"
    assert not (home / "imports" / ("a" * 32)).exists()


@pytest.mark.parametrize("mode", ["append", "merge"])
def test_hooks_merge_the_same_in_both_modes(client, home, draft, mode) -> None:
    files = helper_files([HOOK], name="Root", **{"hooks/notify/run.py": "x"})
    make_import(home, files)  # same name as the draft's root: nothing clashes
    assert merge(client, "a" * 32, mode=mode).status_code == 200
    assert hooks_of(client) == [HOOK]


def test_an_import_without_hooks_leaves_the_draft_without_the_key(
    client, home, draft
) -> None:
    make_import(home, helper_files([]))
    merge(client, "a" * 32)
    assert "hooks" not in client.get(URL).json()["family"]


def test_the_same_hook_is_kept_once_with_its_env_names_joined(
    client, home, draft
) -> None:
    upload_folder(client, files={"run.py": "x"})
    set_hooks(client, [{**HOOK, "env": ["A"]}])
    start = {**HOOK, "id": "start", "event": "turnStart"}
    hooks = [{**HOOK, "id": "notify-copy", "env": ["B", "A"]}, start]
    make_import(home, helper_files(hooks, **{"hooks/notify/run.py": "x"}))
    assert preview(client, "a" * 32).json()["hookConflicts"] == []
    assert merge(client, "a" * 32).status_code == 200
    assert hooks_of(client) == [{**HOOK, "env": ["A", "B"]}, start]


def test_a_hook_id_the_draft_already_uses_gets_a_free_one(client, home, draft) -> None:
    set_hooks(client, [PING])
    theirs = {**PING, "event": "turnEnd", "action": "echo hi"}
    make_import(home, helper_files([theirs]))
    p = preview(client, "a" * 32).json()
    assert any("“ping” is now “ping-2”" in w for w in p["warnings"])
    assert merge(client, "a" * 32).status_code == 200
    assert hooks_of(client) == [PING, {**theirs, "id": "ping-2"}]


@pytest.fixture
def clash(client, home, draft) -> None:
    upload_folder(client, files={"run.py": "mine"})
    set_hooks(client, [HOOK])
    start = {**HOOK, "id": "start", "event": "turnStart"}
    make_import(home, helper_files([start], **{"hooks/notify/run.py": "theirs"}))


START = {**HOOK, "id": "start", "event": "turnStart"}


def test_a_folder_with_other_files_clashes_and_blocks_the_merge(
    client, home, clash
) -> None:
    assert preview(client, "a" * 32).json()["hookConflicts"] == ["notify"]
    r = merge(client, "a" * 32)
    assert r.status_code == 409 and r.json()["error"]["code"] == "unresolved_conflicts"
    assert hooks_of(client) == [HOOK]
    assert (home / "imports" / ("a" * 32)).exists()


def test_dropping_the_imported_folder_drops_its_hooks_too(client, home, clash) -> None:
    r = merge(client, "a" * 32, {"notify": {"drop": True}})
    assert r.status_code == 200
    assert hooks_of(client) == [HOOK]
    assert (
        home / "drafts" / NAME / "hooks" / "notify" / "run.py"
    ).read_text() == "mine"


def test_an_alias_keeps_both_folders_and_moves_only_the_imported_hooks_cwd(
    client, home, clash
) -> None:
    r = merge(client, "a" * 32, {"notify": {"alias": "notify-2"}})
    assert r.status_code == 200
    assert hooks_of(client) == [
        HOOK,
        {**START, "cwd": "notify-2"},
    ]  # the command is as it was
    base = home / "drafts" / NAME / "hooks"
    assert (base / "notify" / "run.py").read_text() == "mine"
    assert (base / "notify-2" / "run.py").read_text() == "theirs"


def test_an_alias_already_in_use_is_refused(client, home, clash) -> None:
    r = merge(client, "a" * 32, {"notify": {"alias": "notify"}})
    assert r.status_code == 422 and "already used" in r.json()["error"]["message"]


def test_a_folder_that_differs_only_by_what_is_left_out_is_the_same(
    client, home, draft
) -> None:
    upload_folder(client, files={"run.py": "x"})
    set_hooks(client, [HOOK])
    cache = home / "drafts" / NAME / "hooks" / "notify" / "__pycache__"
    cache.mkdir()
    (cache / "run.pyc").write_bytes(b"cache")
    make_import(home, helper_files([START], **{"hooks/notify/run.py": "x"}))
    assert preview(client, "a" * 32).json()["hookConflicts"] == []
    assert merge(client, "a" * 32).status_code == 200


def test_a_renamed_agent_and_a_shared_command_are_flagged(client, home, draft) -> None:
    root = {"id": "root", "name": "boss", "mcps": [], "skills": [], "sub-agents": []}
    hooks = [HOOK, {**HOOK, "id": "notify-start", "event": "turnStart"}]
    files: dict = {
        "family.json": json.dumps(family(agents=root, hooks=hooks)),
        "prompts/root.md": "x",
        "hooks/notify/run.py": "x",
    }
    make_import(home, files)
    p = preview(client, "a" * 32).json()
    assert p["renamed"] == {"root": "root-2"}
    assert any("root → root-2" in w for w in p["warnings"])
    assert any("same command" in w for w in p["warnings"])


def test_no_rename_warning_without_hooks(client, home, draft) -> None:
    root = {"id": "root", "name": "boss", "mcps": [], "skills": [], "sub-agents": []}
    files: dict = {
        "family.json": json.dumps(family(agents=root)),
        "prompts/root.md": "x",
    }
    make_import(home, files)
    assert preview(client, "a" * 32).json()["warnings"] == []
