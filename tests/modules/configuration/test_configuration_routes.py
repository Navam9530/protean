import pytest
from helpers import parse_events

from protean import config
from protean.identity import profile

NAME = "me_crew"
URL = f"/api/configuration/families/{NAME}"


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


def blank_draft(client) -> None:
    r = client.post("/api/drafts", json={"kind": "blank", "repo": "crew"})
    assert r.status_code == 201, r.text
    draft = client.get(f"/api/drafts/{NAME}").json()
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


def test_a_blank_family_has_one_unresolved_root_agent(client) -> None:
    blank_draft(client)
    body = client.get(URL).json()
    assert list(body) == ["root"]
    assert body["root"]["connectionId"] == {"value": None, "source": "default"}


def test_a_default_model_resolves_the_root_agent(client) -> None:
    blank_draft(client)
    add_key(client)
    body = client.get(URL).json()["root"]
    assert body["model"] == {"value": "claude-fable-5-2", "source": "default"}
    assert body["contextWindow"]["value"] == 1_000_000


def test_setting_the_agents_own_model_is_stored_and_read_back(client) -> None:
    blank_draft(client)
    r = client.put(
        f"{URL}/agents/root", json={"model": "claude-fable-5-2", "effort": "high"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["model"] == {"value": "claude-fable-5-2", "source": "stored"}
    assert r.json()["effort"] == {"value": "high", "source": "stored"}
    assert client.get(URL).json()["root"]["effort"]["value"] == "high"


def test_an_unknown_agent_is_404(client) -> None:
    blank_draft(client)
    r = client.put(f"{URL}/agents/no-such-agent", json={})
    assert r.status_code == 404, r.text


def test_an_unknown_family_is_404(client) -> None:
    r = client.get("/api/configuration/families/me_nothing")
    assert r.status_code == 404, r.text


def test_background_cannot_be_more_than_active(client) -> None:
    blank_draft(client)
    r = client.put(
        f"{URL}/agents/root",
        json={"maxActiveInstances": 2, "maxBackgroundInstances": 3},
    )
    assert r.status_code == 422, r.text


def test_colours_cover_every_family_and_do_not_change(client) -> None:
    blank_draft(client)
    first = client.get("/api/configuration/colors").json()
    assert NAME in first and "root" in first[NAME]
    again = client.get("/api/configuration/colors").json()
    assert again[NAME] == first[NAME]


def test_a_save_is_blocked_until_a_model_is_configured_then_succeeds(client) -> None:
    blank_draft(client)
    events = parse_events(client.post(f"/api/drafts/{NAME}/save").text)
    assert events[-1][0] == "error"
    assert "runtime setting" in events[-1][1]["message"]
    add_key(client)
    events = parse_events(client.post(f"/api/drafts/{NAME}/save").text)
    assert events[-1][0] == "done", events[-3:]


def test_deleting_the_family_keeps_its_configuration_while_a_draft_of_it_exists(
    client,
) -> None:
    blank_draft(client)
    add_key(client)
    client.put(f"{URL}/agents/root", json={"model": "claude-fable-5-2"})
    assert parse_events(client.post(f"/api/drafts/{NAME}/save").text)[-1][0] == "done"
    folder = config.CONFIGURATION_DIR / NAME
    assert folder.is_dir()
    assert client.post(
        "/api/drafts", json={"kind": "family", "name": NAME}
    ).status_code in (200, 201)
    assert client.delete(f"/api/families/{NAME}").status_code == 204
    assert folder.is_dir()  # the draft still uses it
    assert client.delete(f"/api/drafts/{NAME}").status_code == 204
    assert not folder.is_dir()


def test_configuration_never_lives_inside_a_family_or_draft_folder() -> None:
    folder = config.CONFIGURATION_DIR
    assert not folder.is_relative_to(config.FAMILIES_DIR)
    assert not folder.is_relative_to(config.DRAFTS_DIR)


def test_usage_counts_direct_and_inherited_connections(client) -> None:
    blank_draft(client)
    cid = add_key(client)
    usage = client.get(f"/api/configuration/usage/{cid}").json()
    assert usage == {"direct": {}, "viaDefault": {NAME: 1}}
    client.put(
        f"{URL}/agents/root", json={"connectionId": cid, "model": "claude-fable-5-2"}
    )
    usage = client.get(f"/api/configuration/usage/{cid}").json()
    assert usage == {"direct": {NAME: 1}, "viaDefault": {}}
