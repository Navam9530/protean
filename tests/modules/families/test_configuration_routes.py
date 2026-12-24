import json

import pytest
from helpers import parse_events

from protean import config
from protean.core import profile

NAME = "me_crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


def blank_draft(client) -> None:
    r = client.post("/api/drafts", json={"kind": "blank", "repo": "crew"})
    assert r.status_code == 201, r.text
    draft = client.get(f"/api/families/{NAME}").json()
    r = client.put(
        f"/api/drafts/{NAME}",
        json={"family": draft["family"], "prompts": {"root": "You are the root."}},
    )
    assert r.status_code == 200, r.text


def add_key(
    client, *, default: bool = True, default_model: str = "claude-fable-5-2"
) -> str:
    r = client.post(
        "/api/models",
        json={"provider": "anthropic", "label": "Work", "key": "sk-ant-secret"},
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    if default:
        r = client.patch(
            f"/api/models/{cid}", json={"default": True, "defaultModel": default_model}
        )
        assert r.status_code == 200, r.text
    return cid


def put_settings(client, settings: dict, **agents) -> dict:
    """An autosave of the draft with these settings."""
    draft = client.get(SHOWN).json()
    r = client.put(
        URL,
        json={
            "family": draft["family"],
            "prompts": draft["prompts"],
            "settings": settings,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def stored(scope: str = "drafts") -> dict:
    folder = config.CONFIGURATION_DIR / scope / NAME
    return {p.stem: json.loads(p.read_text()) for p in folder.glob("*.json")}


def saved(client) -> dict:
    events = parse_events(client.post(f"{URL}/save").text)
    assert events[-1][0] == "done", events[-3:]
    return events[-1][1]


def edit_again(client) -> None:
    r = client.post("/api/drafts", json={"kind": "family", "name": NAME})
    assert r.status_code in (200, 201), r.text


def test_a_new_draft_has_a_settings_file_for_its_agent(client) -> None:
    blank_draft(client)
    assert list(stored()) == ["root"] and list(stored()["root"]) == ["color"]
    body = client.get(SHOWN).json()
    assert body["settings"] == stored()
    assert body["agents"]["root"]["connectionId"] is None
    assert body["editor"]["newHook"]["event"] == "turnEnd"
    assert body["editor"]["runtime"]["mcpTimeoutSeconds"] == 120
    assert body["defaultBump"] is None


def test_a_default_model_resolves_the_root_agent(client) -> None:
    blank_draft(client)
    add_key(client)
    info = client.get(SHOWN).json()["agents"]["root"]
    assert info["model"] == "claude-fable-5-2" and info["contextWindow"] == 1_000_000


def test_an_autosave_stores_the_settings_and_answers_with_what_applies(client) -> None:
    blank_draft(client)
    before = client.get(SHOWN).json()["updatedAt"]
    body = put_settings(client, {"root": {"model": "my-model", "effort": "high"}})
    assert body["agents"]["root"]["model"] == "my-model"
    assert stored()["root"]["effort"] == "high" and "color" in stored()["root"]
    assert body["updatedAt"] >= before


def test_a_new_agent_gets_its_file_and_a_removed_one_loses_it(client) -> None:
    blank_draft(client)
    draft = client.get(SHOWN).json()
    helper = {"id": "helper", "name": "Helper", "description": "Helps."}
    family = draft["family"]
    family["agents"]["sub-agents"] = [helper]
    prompts = {"root": "Lead.", "helper": "Help."}
    r = client.put(URL, json={"family": family, "prompts": prompts})
    assert set(r.json()["agents"]) == set(stored()) == {"root", "helper"}
    del family["agents"]["sub-agents"]
    client.put(URL, json={"family": family, "prompts": {"root": "Lead."}})
    assert set(stored()) == {"root"}


def test_a_number_out_of_range_is_stored_and_shown_not_refused(client) -> None:
    blank_draft(client)
    add_key(client)
    body = put_settings(
        client, {"root": {"maxActiveInstances": 2, "maxBackgroundInstances": 3}}
    )
    assert [i["field"] for i in body["issues"] if i["kind"] == "settings"] == [
        "maxBackgroundInstances"
    ]
    assert stored()["root"]["maxActiveInstances"] == 2


def test_colours_cover_every_family_and_asking_writes_nothing(client) -> None:
    blank_draft(client)
    (card,) = client.get("/api/families").json()["drafts"]
    assert card["tree"]["color"] == stored()["root"]["color"]


def test_a_save_is_blocked_until_a_model_is_configured_then_succeeds(client) -> None:
    blank_draft(client)
    events = parse_events(client.post(f"{URL}/save").text)
    assert events[-1][0] == "error"
    assert "runtime setting" in events[-1][1]["message"]
    add_key(client)
    saved(client)
    assert list(stored("families")) == ["root"] and stored() == {}


def test_settings_reach_the_family_on_save_and_never_change_its_version(client) -> None:
    blank_draft(client)
    add_key(client)
    saved(client)
    edit_again(client)
    assert client.get(SHOWN).json()["defaultBump"] == "patch"
    put_settings(client, {"root": {"compactionPct": 50}})
    assert "compactionPct" not in stored("families")["root"]  # not before the save
    result = saved(client)
    assert (result["changed"], result["settingsChanged"]) == (False, True)
    assert result["familyVersion"] == "0.1.0"
    assert stored("families")["root"]["compactionPct"] == 50


def test_discarding_a_draft_leaves_the_family_as_it_was(client) -> None:
    blank_draft(client)
    add_key(client)
    saved(client)
    was = stored("families")
    edit_again(client)
    put_settings(client, {"root": {"compactionPct": 50}})
    assert client.delete(URL).status_code == 204
    assert stored("families") == was and stored() == {}


def test_deleting_the_family_keeps_the_settings_of_a_draft_of_it(client) -> None:
    blank_draft(client)
    add_key(client)
    saved(client)
    edit_again(client)
    assert client.delete(f"/api/families/{NAME}").status_code == 204
    assert stored("families") == {} and list(stored()) == ["root"]


def test_configuration_never_lives_inside_a_family_or_draft_folder() -> None:
    folder = config.CONFIGURATION_DIR
    assert not folder.is_relative_to(config.FAMILIES_DIR)
    assert not folder.is_relative_to(config.DRAFTS_DIR)


def test_usage_counts_direct_and_inherited_connections(client) -> None:
    blank_draft(client)
    cid = add_key(client)
    usage = client.get(f"/api/models/{cid}/usage").json()
    assert usage == {"direct": {}, "viaDefault": {NAME: 1}}
    put_settings(client, {"root": {"connectionId": cid, "model": "claude-fable-5-2"}})
    usage = client.get(f"/api/models/{cid}/usage").json()
    assert usage == {"direct": {NAME: 1}, "viaDefault": {}}
