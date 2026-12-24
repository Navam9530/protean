"""A rename travels with the autosave: the kept values and sign-ins move, unseen by the editor."""

import json

import pytest

from protean import config
from protean.core import profile

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened


def server(mcp_id: str, header: str = "X-Token") -> dict:
    return {
        "id": mcp_id,
        "managedBy": "external",
        "url": "https://jira.example/mcp",
        "clientHeaders": [header],
    }


def put(client, agents: dict, **more) -> None:
    doc = client.get(SHOWN).json()
    doc["family"]["agents"] = agents
    ids = [agents["id"], *(a["id"] for a in agents.get("sub-agents", []))]
    body = {
        "family": doc["family"],
        "prompts": {i: "Work." for i in ids},
        **more,
    }
    r = client.put(URL, json=body)
    assert r.status_code == 200, r.text


def tree(mcps: list, child: str = "helper") -> dict:
    root = {"id": "root", "name": "Root", "description": "Leads."}
    helper = {"id": child, "name": "H", "description": "Helps.", "mcps": mcps}
    return {**root, "sub-agents": [helper]}


def kept(agent: str, mcp: str, scope: str = "drafts") -> dict | None:
    path = config.KEYS_DIR / scope / NAME / "mcps" / agent / f"{mcp}.json"
    return json.loads(path.read_text()) if path.is_file() else None


def moved(was: tuple[str, str], now: tuple[str, str], **names) -> dict:
    return {
        "kind": "mcps",
        "wasAgentId": was[0],
        "wasItemId": was[1],
        "agentId": now[0],
        "itemId": now[1],
        "names": names,
    }


def secrets(agent: str, mcp: str, header: str, value: str) -> dict:
    return {"mcps": {agent: {mcp: {"clientHeaders": {header: value}}}}}


@pytest.fixture
def draft(client) -> None:
    profile.set_github("me", None)
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    put(
        client,
        tree([server("jira")]),
        secrets=secrets("helper", "jira", "X-Token", "s3cret"),
    )


def test_a_renamed_server_and_agent_take_their_values_and_sign_in(
    client, draft
) -> None:
    path = config.KEYS_DIR / "drafts" / NAME / "mcps" / "helper" / "jira.json"
    sign_in = {"url": "https://jira.example/mcp", "tokens": {"access_token": "at"}}
    path.write_text(json.dumps({**json.loads(path.read_text()), "oauth": sign_in}))
    put(
        client,
        tree([server("tickets")], "aide"),
        moves=[moved(("helper", "jira"), ("aide", "tickets"))],
    )
    assert kept("helper", "jira") is None
    assert kept("aide", "tickets") == {
        "clientHeaders": {"X-Token": "s3cret"},
        "oauth": sign_in,
    }


def test_a_renamed_name_takes_its_value(client, draft) -> None:
    move = moved(
        ("helper", "jira"), ("helper", "jira"), clientHeaders={"X-Key": "X-Token"}
    )
    put(client, tree([server("jira", "X-Key")]), moves=[move])
    assert kept("helper", "jira") == {"clientHeaders": {"X-Key": "s3cret"}}


def test_two_servers_can_swap_ids(client, draft) -> None:
    both = [server("jira"), server("docs")]
    put(client, tree(both), secrets=secrets("helper", "docs", "X-Token", "other"))
    swap = [
        moved(("helper", "jira"), ("helper", "docs")),
        moved(("helper", "docs"), ("helper", "jira")),
    ]
    put(client, tree(both), moves=swap)
    assert (kept("helper", "docs") or {})["clientHeaders"]["X-Token"] == "s3cret"
    assert (kept("helper", "jira") or {})["clientHeaders"]["X-Token"] == "other"


def test_a_move_sent_twice_changes_nothing_more(client, draft) -> None:
    move = [moved(("helper", "jira"), ("helper", "tickets"))]
    put(client, tree([server("tickets")]), moves=move)
    put(client, tree([server("tickets")]), moves=move)
    assert kept("helper", "tickets") == {"clientHeaders": {"X-Token": "s3cret"}}


def test_an_id_that_would_leave_the_folder_is_refused(client, draft) -> None:
    doc = client.get(SHOWN).json()
    body = {
        "family": doc["family"],
        "prompts": doc["prompts"],
        "moves": [moved(("helper", "jira"), ("..", "x"))],
    }
    assert client.put(URL, json=body).status_code == 422
    assert kept("helper", "jira") is not None


def test_a_hook_takes_its_values_to_a_new_id_and_names(client, draft) -> None:
    def hooks(hook_id: str, name: str) -> dict:
        root = tree([server("jira")])
        root["hooks"] = [
            {"id": hook_id, "event": "turnEnd", "action": "true", "env": [name]}
        ]
        return root

    given = secrets("helper", "jira", "X-Token", "s3cret")
    given["hooks"] = {"root": {"notify": {"API_KEY": "hook-1"}}}
    put(client, hooks("notify", "API_KEY"), secrets=given)
    move = {
        "kind": "hooks",
        "wasAgentId": "root",
        "wasItemId": "notify",
        "agentId": "root",
        "itemId": "ping",
        "names": {"env": {"TOKEN": "API_KEY"}},
    }
    put(client, hooks("ping", "TOKEN"), moves=[move])
    folder = config.KEYS_DIR / "drafts" / NAME / "hooks" / "root"
    assert [p.name for p in folder.iterdir()] == ["ping.json"]
    assert json.loads((folder / "ping.json").read_text()) == {"TOKEN": "hook-1"}
