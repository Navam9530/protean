"""The values of MCP servers, skills and hooks. A draft or a family answers with which names have a
value, never the values; one entry's values come from the values routes; and what the editor sends is
applied to what is stored (a value it did not send is kept)."""

import json
import shutil

import pytest
from helpers import env_values, mcp_values

from protean.core import profile
from protean.modules.families.schemas import FamilyOut

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
ROOT = f"/api/families/{NAME}/agents/root"

AGENT = {
    "mcps": [
        {
            "id": "jira",
            "managedBy": "external",
            "url": "https://x.test/mcp",
            "clientHeaders": ["X-Org"],
            "oauth": {"clientId": "abc"},
        },
        {
            "id": "files",
            "managedBy": "harness",
            "transport": "stdio",
            "command": "python3",
            "serverEnv": ["TOKEN", "REGION"],
        },
    ],
    "skills": [{"id": "lint", "env": ["GITHUB_TOKEN"]}],
    "hooks": [
        {"id": "notify", "event": "agentStart", "action": "echo hi", "env": ["API_KEY"]}
    ],
}
SECRETS = {
    "mcps": {
        "root": {
            "jira": {
                "clientHeaders": {"X-Org": "org-s3cret-1"},
                "oauthClientSecret": "client-s3cret-2",
            },
            "files": {"serverEnv": {"TOKEN": "env-s3cret-3", "REGION": "eu"}},
        }
    },
    "skills": {"root": {"lint": {"GITHUB_TOKEN": "skill-s3cret-4"}}},
    "hooks": {"root": {"notify": {"API_KEY": "hook-s3cret-5"}}},
}
PLANTED = [
    "org-s3cret-1",
    "client-s3cret-2",
    "env-s3cret-3",
    "skill-s3cret-4",
    "hook-s3cret-5",
]


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)  # the owner part of new names


def put(client, agent: dict | None = None, secrets: dict | None = None) -> dict:
    """Autosave the draft, with `agent` merged into the root agent and, when given, `secrets`."""
    doc = client.get(SHOWN).json()
    doc["family"]["agents"].update(agent or {})
    body = {"family": doc["family"], "prompts": doc["prompts"]}
    if secrets is not None:
        body["secrets"] = secrets
    r = client.put(URL, json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def filled(client) -> None:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    put(client, AGENT, SECRETS)


def mcp(client, mcp_id: str) -> dict:
    return mcp_values(client, f"{ROOT}/mcps/{mcp_id}/values")


# ---- what a draft or a family answers with ---------------------------------------------------
def test_a_draft_answers_with_the_names_that_have_a_value(client, filled) -> None:
    r = client.get(SHOWN)
    assert "secrets" not in r.json()
    assert r.json()["stored"] == {
        "mcps": {
            "root": {
                "jira": {
                    "clientHeaders": ["X-Org"],
                    "serverEnv": [],
                    "oauthClientSecret": True,
                },
                "files": {
                    "clientHeaders": [],
                    "serverEnv": ["TOKEN", "REGION"],
                    "oauthClientSecret": False,
                },
            }
        },
        "skills": {"root": {"lint": ["GITHUB_TOKEN"]}},
        "hooks": {"root": {"notify": ["API_KEY"]}},
    }


def test_no_answer_of_a_draft_or_a_family_carries_a_value(client, home, filled) -> None:
    assert not {"secrets"} & set(FamilyOut.model_fields)  # create, open and merge
    shutil.copytree(home / "drafts" / NAME, home / "families" / NAME)
    shutil.copytree(home / "keys" / "drafts" / NAME, home / "keys" / "families" / NAME)
    answers = [
        client.get(SHOWN),
        client.get(f"/api/families/{NAME}"),
        client.post("/api/drafts", json={"kind": "family", "name": NAME}),
        client.put(URL, json={**client.get(SHOWN).json(), "secrets": SECRETS}),
    ]
    for r in answers:
        assert r.status_code in (200, 201), r.text
        for planted in PLANTED:
            assert planted not in r.text
    assert answers[1].json()["stored"]["skills"] == {"root": {"lint": ["GITHUB_TOKEN"]}}


def test_an_entry_with_nothing_stored_is_left_out(client, home, filled) -> None:
    put(client, {"skills": []}, {})  # the skill is gone: its file too
    assert client.get(SHOWN).json()["stored"]["skills"] == {}
    assert not (home / "keys" / "drafts" / NAME / "skills").exists()


# ---- one entry's values ----------------------------------------------------------------------
def test_one_entrys_values_are_asked_for_with_a_post(client, filled) -> None:
    assert mcp(client, "jira") == {
        "clientHeaders": {"X-Org": "org-s3cret-1"},
        "serverEnv": {},
        "oauthClientSecret": "client-s3cret-2",
    }
    assert mcp(client, "files")["serverEnv"] == {
        "TOKEN": "env-s3cret-3",
        "REGION": "eu",
    }
    assert env_values(client, f"{ROOT}/skills/lint/values") == {
        "GITHUB_TOKEN": "skill-s3cret-4"
    }
    assert env_values(client, f"{ROOT}/hooks/notify/values") == {
        "API_KEY": "hook-s3cret-5"
    }
    got = client.get(f"{ROOT}/skills/lint/values/env/GITHUB_TOKEN")  # never a GET
    assert got.status_code in (404, 405) and "skill-s3cret-4" not in got.text


def test_a_saved_familys_values_are_asked_for_the_same_way(
    client, home, filled
) -> None:
    shutil.copytree(home / "drafts" / NAME, home / "families" / NAME)
    shutil.copytree(home / "keys" / "drafts" / NAME, home / "keys" / "families" / NAME)
    shutil.rmtree(home / "drafts" / NAME)  # with no draft, the saved family is asked
    r = client.post(f"/api/families/{NAME}/agents/root/hooks/notify/values/env/API_KEY")
    assert r.json() == {"value": "hook-s3cret-5"}


def test_the_tokens_of_a_sign_in_are_never_part_of_them(client, home, filled) -> None:
    file = home / "keys" / "drafts" / NAME / "mcps" / "root" / "jira.json"
    data = json.loads(file.read_text())
    data["oauth"]["tokens"] = {"access_token": "at-1"}
    file.write_text(json.dumps(data))
    r = client.post(f"{ROOT}/mcps/jira/values/oauth/clientSecret")
    assert r.json() == {"value": "client-s3cret-2"}
    assert "at-1" not in r.text
    assert "at-1" not in client.get(SHOWN).text


def test_a_name_with_nothing_kept_answers_null(client, filled) -> None:
    for path in ("mcps/nothing/values/env/TOKEN", "skills/lint/values/env/NO_SUCH"):
        assert client.post(f"{ROOT}/{path}").json() == {"value": None}


def test_another_website_cannot_ask_for_them(client, filled) -> None:
    """The reason for a POST: the origin check of the local guard refuses a page that is not Protean's."""
    r = client.post(
        f"{ROOT}/skills/lint/values/env/GITHUB_TOKEN",
        headers={"Origin": "http://evil.example"},
    )
    assert (r.status_code, r.json()["error"]["code"]) == (403, "forbidden_origin")
    assert "skill-s3cret-4" not in r.text
    ours = client.post(
        f"{ROOT}/skills/lint/values/env/GITHUB_TOKEN",
        headers={"Origin": "http://localhost:9530"},
    )
    assert ours.json() == {"value": "skill-s3cret-4"}


def test_a_family_that_does_not_exist_is_a_404(client) -> None:
    r = client.post("/api/families/me_nobody/agents/root/mcps/jira/values/env/TOKEN")
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")


def test_an_id_that_is_not_an_id_is_refused(client, filled) -> None:
    for path in (
        f"/api/families/{NAME}/agents/Root/mcps/jira/values/env/TOKEN",
        f"/api/families/{NAME}/agents/root/mcps/J!ra/values/env/TOKEN",
        "/api/families/not-a-name/agents/root/mcps/jira/values/env/TOKEN",
        f"/api/families/{NAME}/agents/root/plugins/jira/values/env/TOKEN",
    ):
        assert client.post(path).status_code == 422, path


# ---- what the editor sends is applied, not copied over what is stored ------------------------
def test_a_value_the_editor_did_not_send_is_kept(client, filled) -> None:
    put(client, secrets={"skills": {"root": {"lint": {"GITHUB_TOKEN": "skill-new-6"}}}})
    assert env_values(client, f"{ROOT}/skills/lint/values") == {
        "GITHUB_TOKEN": "skill-new-6"
    }
    assert mcp(client, "jira")["clientHeaders"] == {"X-Org": "org-s3cret-1"}
    assert mcp(client, "files")["serverEnv"]["TOKEN"] == "env-s3cret-3"
    assert env_values(client, f"{ROOT}/hooks/notify/values") == {
        "API_KEY": "hook-s3cret-5"
    }


def test_an_autosave_that_sends_no_values_keeps_them_all(client, filled) -> None:
    put(client)
    put(client, secrets={})
    assert mcp(client, "files")["serverEnv"] == {
        "TOKEN": "env-s3cret-3",
        "REGION": "eu",
    }
    assert env_values(client, f"{ROOT}/skills/lint/values") == {
        "GITHUB_TOKEN": "skill-s3cret-4"
    }


def test_a_value_sent_empty_is_cleared_and_save_would_miss_it(client, filled) -> None:
    saved = put(
        client, secrets={"mcps": {"root": {"files": {"serverEnv": {"REGION": ""}}}}}
    )
    assert mcp(client, "files")["serverEnv"] == {"TOKEN": "env-s3cret-3"}
    assert client.get(SHOWN).json()["stored"]["mcps"]["root"]["files"]["serverEnv"] == [
        "TOKEN"
    ]
    missing = [
        (i["kind"], i["itemId"], i["field"], i["name"])
        for i in saved["issues"]
        if i["message"].endswith("needs a value.")
    ]
    assert missing == [("mcp", "files", "serverEnv", "REGION")]


def test_the_client_secret_is_kept_unless_the_editor_sends_one(client, filled) -> None:
    put(client, secrets={"mcps": {"root": {"jira": {"clientHeaders": {"X-Org": "b"}}}}})
    got = mcp(client, "jira")
    assert got["clientHeaders"] == {"X-Org": "b"}
    assert got["oauthClientSecret"] == "client-s3cret-2"
    put(client, secrets={"mcps": {"root": {"jira": {"oauthClientSecret": "next"}}}})
    assert mcp(client, "jira")["oauthClientSecret"] == "next"
    assert mcp(client, "jira")["clientHeaders"] == {"X-Org": "b"}
    put(client, secrets={"mcps": {"root": {"jira": {"oauthClientSecret": ""}}}})
    assert mcp(client, "jira")["oauthClientSecret"] is None
    stored = client.get(SHOWN).json()["stored"]["mcps"]["root"]["jira"]
    assert stored["oauthClientSecret"] is False and stored["clientHeaders"] == ["X-Org"]


def test_a_removed_name_loses_its_value_even_when_nothing_is_sent(
    client, home, filled
) -> None:
    files = {**AGENT["mcps"][1], "serverEnv": ["REGION"]}  # TOKEN is gone
    put(client, {"mcps": [AGENT["mcps"][0], files], "skills": [{"id": "lint"}]})
    assert mcp(client, "files")["serverEnv"] == {"REGION": "eu"}
    assert (
        env_values(client, f"{ROOT}/skills/lint/values") == {}
    )  # no env left: no file
    assert not (home / "keys" / "drafts" / NAME / "skills").exists()


def test_removing_every_entry_leaves_no_folder_behind(client, home, filled) -> None:
    put(client, {"mcps": [], "skills": [], "hooks": []})
    assert not (home / "keys" / "drafts" / NAME).exists()
    assert client.get(SHOWN).json()["stored"] == {"mcps": {}, "skills": {}, "hooks": {}}


@pytest.mark.parametrize(
    "path",
    ["skills/lint/values/headers/GITHUB_TOKEN", "hooks/notify/values/oauth/API_KEY"],
)
def test_a_skill_or_hook_has_only_env_values(client, filled, path: str) -> None:
    r = client.post(f"{ROOT}/{path}")
    assert r.status_code == 422 and "s3cret" not in r.text
