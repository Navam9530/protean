"""Listing the tools of an MCP server: connecting to it, and what each tool takes."""

import json
import os
import sys
from pathlib import Path

import pytest

from protean.core import profile
from protean.modules.items.schemas import params_of

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
LEGACY = str(Path(__file__).parents[2] / "runtime" / "servers" / "legacy.py")
SCHEMA = {
    "type": "object",
    "properties": {
        "note": {"type": "string", "description": "Say something."},
        "limit": {"type": ["integer", "null"]},
        "path": {"type": "string", "description": "Where."},
    },
    "required": ["path"],
}


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


def with_server(client, **fields) -> str:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    doc = client.get(SHOWN).json()
    doc["family"]["agents"]["mcps"] = [
        {
            "id": "files",
            "managedBy": "harness",
            "transport": "stdio",
            "command": sys.executable,
            "args": [LEGACY],
            **fields,
        }
    ]
    doc["prompts"] = {"root": "You lead."}
    assert client.put(URL, json=doc).status_code == 200
    return f"{SHOWN}/agents/root/mcps/files/tools"


def test_it_lists_the_tools_with_what_they_take(client, monkeypatch) -> None:
    monkeypatch.setenv("TOOLS", "read_file,write_file")
    monkeypatch.setenv("SCHEMA", json.dumps(SCHEMA))
    r = client.post(with_server(client))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["server"] == "legacy 1.0"
    assert [t["name"] for t in out["tools"]] == ["read_file", "write_file"]
    first = out["tools"][0]
    assert first["description"] == "Does read_file."
    assert first["params"] == [  # the required one first
        {"name": "path", "type": "string", "required": True, "description": "Where."},
        {
            "name": "note",
            "type": "string",
            "required": False,
            "description": "Say something.",
        },
        {
            "name": "limit",
            "type": "integer | null",
            "required": False,
            "description": "",
        },
    ]


def test_a_server_without_parameters_lists_none(client, monkeypatch) -> None:
    monkeypatch.setenv("TOOLS", "ping")
    out = client.post(with_server(client)).json()
    assert out["tools"] == [{"name": "ping", "description": "Does ping.", "params": []}]


def test_a_server_that_cannot_be_started_says_why(client) -> None:
    r = client.post(with_server(client, command="no-such-program-here", args=[]))
    assert (r.status_code, r.json()["error"]["code"]) == (422, "mcp_failed")
    assert "no-such-program-here" in r.json()["error"]["message"]


def test_an_unknown_server_or_draft_is_a_404(client) -> None:
    with_server(client)
    for url in (
        f"{SHOWN}/agents/root/mcps/nope/tools",
        "/api/families/me_nope/agents/root/mcps/files/tools",
    ):
        assert client.post(url).status_code == 404


def test_the_types_of_parameters() -> None:
    schema = {
        "properties": {
            "a": {"type": "array", "items": {"type": "string"}},
            "b": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "c": {"enum": ["x", "y"]},
            "d": {},
        }
    }
    assert {p.name: p.type for p in params_of(schema)} == {
        "a": "array of string",
        "b": "string | null",
        "c": "enum",
        "d": None,
    }


def test_a_schema_without_properties_has_no_parameters() -> None:
    assert params_of({"type": "object"}) == []
    assert params_of({"properties": "nonsense"}) == []


def test_a_server_that_protean_started_is_stopped_once_it_has_answered(
    client, monkeypatch, tmp_path
) -> None:
    pidfile = tmp_path / "pid"
    monkeypatch.setenv("PIDFILE", str(pidfile))
    assert client.post(with_server(client)).status_code == 200
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
