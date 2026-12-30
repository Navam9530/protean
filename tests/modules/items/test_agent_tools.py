"""The tools Protean itself gives each agent, for "Reveal tools": what only a persistent instance
gets is marked."""

import json

from fastapi.testclient import TestClient
from helpers import add_default_model

from protean import config

NAME = "me_crew"


def agent(id: str, *subs: dict) -> dict:
    return {
        "id": id,
        "name": id.title(),
        "description": "Works.",
        "sub-agents": list(subs),
    }


def tools_of(client: TestClient, agent_id: str) -> tuple[dict, str | None]:
    """Each tool with whether it is marked and which parameters are; and the note."""
    got = client.get(f"/api/families/{NAME}/agents/{agent_id}/tools")
    assert got.status_code == 200, got.text
    body = got.json()
    marked = {
        t["name"]: (
            t["conditional"],
            [p["name"] for p in t["params"] if p["conditional"]],
        )
        for t in body["tools"]
    }
    return marked, body["note"]


def test_what_each_agent_is_given(client: TestClient) -> None:
    folder = config.FAMILIES_DIR / NAME
    folder.mkdir(parents=True)
    doc = {"agents": agent("lead", agent("digger", agent("scout")), agent("writer"))}
    (folder / "family.json").write_text(json.dumps(doc))
    add_default_model()

    root, note = tools_of(client, "lead")
    assert list(root) == ["create", "resume", "bash", "get_state", "stop"]
    assert note is None and not any(c or p for c, p in root.values())

    digger, note = tools_of(client, "digger")
    assert note and "persistent" in note
    assert digger == {
        "create": (False, ["background"]),
        "resume": (False, ["background"]),
        "bash": (False, ["background"]),
        "get_state": (False, []),
        "stop": (True, []),
        "delete": (True, []),
    }
    writer, _ = tools_of(client, "writer")
    assert writer == {
        "bash": (False, ["background"]),
        "get_state": (True, []),
        "stop": (True, []),
    }
    assert client.get(f"/api/families/{NAME}/agents/nobody/tools").status_code == 404
