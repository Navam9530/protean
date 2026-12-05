import json

import httpx
import pytest
import respx
from helpers import family, good_files, make_import, make_zip, parse_events

from protean.identity import profile

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
HOOK = {"event": "turnEnd", "action": "notify"}


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def draft(client) -> None:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})


def upload_action(client, action="notify", files=None, url=URL):
    files = files or {"run.py": "print(1)"}
    parts = [("files", (f"{action}/{p}", t.encode())) for p, t in files.items()]
    return client.put(f"{url}/actions/{action}", files=parts)


def set_hooks(client, hooks, secrets=None) -> None:
    doc = client.get(URL).json()
    doc["family"]["hooks"] = hooks
    doc["prompts"] = {"lead": "You lead."}  # a blank draft has none yet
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


@pytest.mark.parametrize(
    ("hooks", "message"),
    [
        ([{"event": "nope", "action": "a"}], "unknown event"),
        ([{"event": "turnEnd", "action": "../x"}], "lowercase"),
        ([{"event": "turnEnd", "action": "a", "env": ["1BAD"]}], "environment"),
        ([HOOK, {**HOOK, "env": ["X"]}], "same event and action twice"),
        ([{"event": "turnEnd"}], "action"),
        ([{**HOOK, "id": "h1"}], "id"),
    ],
)
def test_bad_hooks_make_an_invalid_family(client, home, hooks, message) -> None:
    r = import_family(client, home, hooks)
    assert r.status_code == 422 and message in r.json()["error"]["message"]


def test_the_same_action_for_two_events_is_valid(client, home) -> None:
    hooks = [HOOK, {"event": "turnStart", "action": "notify"}]
    assert import_family(client, home, hooks).status_code == 201


def test_a_family_without_hooks_keeps_its_family_json_free_of_the_key(
    client, home, draft
) -> None:
    assert "hooks" not in json.loads(
        (home / "drafts" / NAME / "family.json").read_text()
    )


# ---- upload and autosave --------------------------------------------------------------------


def test_an_action_folder_is_stored_at_family_level_and_checks_nothing(
    client, home, draft
) -> None:
    r = upload_action(client, files={"anything.txt": "x", "sub/b.bin": "y"})
    assert r.status_code == 200 and r.json() == {"files": 2}
    base = home / "drafts" / NAME / "actions" / "notify"
    assert (base / "anything.txt").is_file() and (base / "sub" / "b.bin").is_file()


def test_uploading_an_action_again_replaces_it(client, home, draft) -> None:
    upload_action(client, files={"old.py": "x"})
    upload_action(client, files={"new.py": "y"})
    base = home / "drafts" / NAME / "actions"
    assert [p.name for p in (base / "notify").iterdir()] == ["new.py"]
    assert [p.name for p in base.iterdir()] == ["notify"]


def test_an_upload_needs_files_and_a_valid_id(client, home, draft) -> None:
    assert client.put(f"{URL}/actions/notify", files=[]).status_code == 422
    assert upload_action(client, action="Bad_Id").status_code == 422


def test_autosave_refuses_an_unsafe_action_id(client, home, draft) -> None:
    doc = client.get(URL).json()
    doc["family"]["hooks"] = [{"event": "turnEnd", "action": "../../x"}]
    r = client.put(URL, json=doc)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_draft"


# ---- save -----------------------------------------------------------------------------------


def test_save_has_a_hooks_stage_and_copies_only_listed_actions(
    client, home, draft
) -> None:
    upload_action(client, "notify")
    upload_action(client, "stray")
    set_hooks(client, [HOOK])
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
    assert any("actions/stray/" in d["message"] for e, d in events if e == "warning")
    saved = home / "families" / NAME
    assert (saved / "actions" / "notify" / "run.py").is_file()
    assert not (saved / "actions" / "stray").exists()
    assert json.loads((saved / "family.json").read_text())["hooks"] == [HOOK]


def test_a_missing_action_folder_fails_the_hooks_stage(client, home, draft) -> None:
    set_hooks(client, [HOOK])
    events = save(client)
    assert events[-1][0] == "error"
    assert "actions/notify/" in events[-1][1]["message"]
    assert stage_states(events)["hooks"] == "error"
    assert (
        "action",
        {"id": "notify", "state": "error", "message": "Missing: actions/notify/"},
    ) in events


def test_an_action_shared_by_events_is_only_a_warning(client, home, draft) -> None:
    upload_action(client)
    set_hooks(client, [HOOK, {"event": "turnStart", "action": "notify"}])
    events = save(client)
    assert events[-1][0] == "done"
    messages = [d["message"] for e, d in events if e == "warning"]
    assert any("notify" in m and "split" in m for m in messages)
    assert stage_states(events)["hooks"] == "warning"


def test_editing_a_saved_family_keeps_its_actions(client, home, draft) -> None:
    upload_action(client)
    set_hooks(client, [HOOK])
    save(client)
    client.post("/api/drafts", json={"kind": "family", "name": NAME})
    assert (home / "drafts" / NAME / "actions" / "notify" / "run.py").is_file()


# ---- values ---------------------------------------------------------------------------------


def test_an_action_without_its_values_blocks_save(client, home, draft) -> None:
    upload_action(client)
    set_hooks(client, [{**HOOK, "env": ["API_KEY"]}])
    events = save(client)
    assert events[-1][0] == "error"
    assert "hook action notify: API_KEY" in events[-1][1]["message"]


def test_action_values_live_in_the_keys_folder_and_follow_a_save(
    client, home, draft
) -> None:
    upload_action(client)
    set_hooks(
        client,
        [{**HOOK, "env": ["API_KEY"]}],
        {"actions": {"notify": {"API_KEY": "s3cret"}}},
    )
    key = home / "keys" / "drafts" / NAME / "actions" / "notify.json"
    assert json.loads(key.read_text()) == {"API_KEY": "s3cret"}
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert client.get(URL).json()["secrets"]["actions"] == {
        "notify": {"API_KEY": "s3cret"}
    }
    assert "s3cret" not in (home / "drafts" / NAME / "family.json").read_text()
    assert save(client)[-1][0] == "done"
    saved_key = home / "keys" / "families" / NAME / "actions" / "notify.json"
    assert json.loads(saved_key.read_text()) == {"API_KEY": "s3cret"}
    assert not key.exists()


def test_one_action_in_two_hooks_needs_the_names_of_both(client, home, draft) -> None:
    upload_action(client)
    hooks = [
        {**HOOK, "env": ["A"]},
        {"event": "turnStart", "action": "notify", "env": ["B", "A"]},
    ]
    set_hooks(client, hooks, {"actions": {"notify": {"A": "1", "B": "2", "C": "3"}}})
    key = home / "keys" / "drafts" / NAME / "actions" / "notify.json"
    assert json.loads(key.read_text()) == {"A": "1", "B": "2"}  # C is not listed


def test_removing_a_hook_deletes_its_values(client, home, draft) -> None:
    upload_action(client)
    set_hooks(client, [{**HOOK, "env": ["A"]}], {"actions": {"notify": {"A": "1"}}})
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
                family(hooks=[HOOK, {"event": "turnStart", "action": "notify"}])
            ),
            "actions/notify/run.py": "x",
            "actions/other/run.py": "x",
        }
    )
    events = do_import(client, files)
    assert events[-1][0] == "done"
    assert stage_states(events)["hooks"] == "warning"
    messages = [d["message"] for e, d in events if e == "warning"]
    assert any("split" in m for m in messages)
    assert any("actions/other/" in m for m in messages)


def test_import_with_a_missing_action_folder_fails(client, home) -> None:
    files = good_files(**{"family.json": json.dumps(family(hooks=[HOOK]))})
    events = do_import(client, files)
    assert events[-1][0] == "error" and "actions/notify/" in events[-1][1]["message"]


def test_creating_a_draft_from_an_import_brings_its_actions(client, home) -> None:
    r = import_family(client, home, [HOOK], {"actions/notify/run.py": "x"})
    assert r.status_code == 201
    assert (home / "drafts" / NAME / "actions" / "notify" / "run.py").is_file()


# ---- reveal ---------------------------------------------------------------------------------


@pytest.fixture
def opened(monkeypatch) -> list:
    from protean.modules.reveal import service

    calls: list = []
    monkeypatch.setattr(service, "open_folder", calls.append)
    return calls


def test_an_action_folder_is_opened(client, home, draft, opened) -> None:
    upload_action(client)
    body = {"scope": "draft", "name": NAME, "kind": "actions", "itemId": "notify"}
    assert client.post("/api/reveal", json=body).status_code == 204
    assert opened == [home / "drafts" / NAME / "actions" / "notify"]


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "actions", "agentId": "lead", "itemId": "notify"},
        {"kind": "actions"},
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
    body = {"importId": import_id, "parentId": "lead", "mode": mode}
    return client.post(f"{URL}/merge/preview", json=body)


def merge(client, import_id, actions=None, mode="append"):
    body = {"importId": import_id, "parentId": "lead", "mode": mode}
    return client.post(f"{URL}/merge", json={**body, "actions": actions or {}})


def hooks_of(client) -> list:
    return client.get(URL).json()["family"].get("hooks", [])


def test_the_imports_hooks_and_actions_join_the_draft(client, home, draft) -> None:
    hooks = [{**HOOK, "env": ["A"]}]
    make_import(home, helper_files(hooks, **{"actions/notify/run.py": "x"}))
    r = merge(client, "a" * 32)
    assert r.status_code == 200
    assert hooks_of(client) == hooks
    assert (home / "drafts" / NAME / "actions" / "notify" / "run.py").read_text() == "x"
    assert not (home / "imports" / ("a" * 32)).exists()


@pytest.mark.parametrize("mode", ["append", "merge"])
def test_hooks_merge_the_same_in_both_modes(client, home, draft, mode) -> None:
    files = helper_files([HOOK], name="lead", **{"actions/notify/run.py": "x"})
    make_import(home, files)  # same name as the draft's lead: nothing clashes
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
    upload_action(client, files={"run.py": "x"})
    set_hooks(client, [{**HOOK, "env": ["A"]}])
    hooks = [{**HOOK, "env": ["B", "A"]}, {"event": "turnStart", "action": "notify"}]
    make_import(home, helper_files(hooks, **{"actions/notify/run.py": "x"}))
    assert preview(client, "a" * 32).json()["actionConflicts"] == []
    assert merge(client, "a" * 32).status_code == 200
    assert hooks_of(client) == [
        {**HOOK, "env": ["A", "B"]},
        {"event": "turnStart", "action": "notify"},
    ]


@pytest.fixture
def clash(client, home, draft) -> None:
    upload_action(client, files={"run.py": "mine"})
    set_hooks(client, [HOOK])
    hooks = [{"event": "turnStart", "action": "notify"}]
    make_import(home, helper_files(hooks, **{"actions/notify/run.py": "theirs"}))


def test_an_action_with_other_files_clashes_and_blocks_the_merge(
    client, home, clash
) -> None:
    assert preview(client, "a" * 32).json()["actionConflicts"] == ["notify"]
    r = merge(client, "a" * 32)
    assert r.status_code == 409 and r.json()["error"]["code"] == "unresolved_conflicts"
    assert hooks_of(client) == [HOOK]
    assert (home / "imports" / ("a" * 32)).exists()


def test_dropping_the_imported_action_drops_its_hooks_too(client, home, clash) -> None:
    r = merge(client, "a" * 32, {"notify": {"drop": True}})
    assert r.status_code == 200
    assert hooks_of(client) == [HOOK]
    assert (
        home / "drafts" / NAME / "actions" / "notify" / "run.py"
    ).read_text() == "mine"


def test_an_alias_keeps_both_and_rewrites_the_imported_hooks(
    client, home, clash
) -> None:
    r = merge(client, "a" * 32, {"notify": {"alias": "notify-2"}})
    assert r.status_code == 200
    assert hooks_of(client) == [HOOK, {"event": "turnStart", "action": "notify-2"}]
    base = home / "drafts" / NAME / "actions"
    assert (base / "notify" / "run.py").read_text() == "mine"
    assert (base / "notify-2" / "run.py").read_text() == "theirs"


def test_an_alias_already_in_use_is_refused(client, home, clash) -> None:
    r = merge(client, "a" * 32, {"notify": {"alias": "notify"}})
    assert r.status_code == 422 and "already used" in r.json()["error"]["message"]


def test_a_renamed_agent_and_a_shared_action_are_flagged(client, home, draft) -> None:
    root = {"id": "lead", "name": "boss", "mcps": [], "skills": [], "sub-agents": []}
    hooks = [HOOK, {"event": "turnStart", "action": "notify"}]
    files: dict = {
        "family.json": json.dumps(family(agents=root, hooks=hooks)),
        "prompts/lead.md": "x",
        "actions/notify/run.py": "x",
    }
    make_import(home, files)
    p = preview(client, "a" * 32).json()
    assert p["renamed"] == {"lead": "lead-2"}
    assert any("lead → lead-2" in w for w in p["warnings"])
    assert any("split" in w for w in p["warnings"])


def test_no_rename_warning_without_hooks(client, home, draft) -> None:
    root = {"id": "lead", "name": "boss", "mcps": [], "skills": [], "sub-agents": []}
    files: dict = {
        "family.json": json.dumps(family(agents=root)),
        "prompts/lead.md": "x",
    }
    make_import(home, files)
    assert preview(client, "a" * 32).json()["warnings"] == []
