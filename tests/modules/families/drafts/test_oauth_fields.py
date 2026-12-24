"""The sign-in parts of an MCP server entry: `oauth` and `headersHelper`, which only http servers have,
and where the values and sign-ins of an entry are kept."""

import json

import pytest
from helpers import mcp_values

from protean import config
from protean.core import profile
from protean.family import values

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
EXTERNAL = {"id": "notion", "managedBy": "external", "url": "https://mcp.example/mcp"}


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def draft(client) -> dict:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    return client.get(SHOWN).json()


def put(client, doc: dict) -> list[dict]:
    r = client.put(URL, json=doc)
    assert r.status_code == 200, r.text
    return r.json()["issues"]


def mcp_issues(issues: list[dict], item: str = "notion") -> list[tuple[str, str]]:
    return [
        (i["field"], i["message"])
        for i in issues
        if i["kind"] == "mcp" and i["itemId"] == item and i["severity"] == "error"
    ]


def test_an_http_server_can_have_oauth_and_a_headers_helper(client, draft) -> None:
    entry = {
        **EXTERNAL,
        "oauth": {
            "clientId": "abc",
            "callbackPort": 8080,
            "scopes": "read write",
            "authServerMetadataUrl": "https://auth.example.com/.well-known/openid-configuration",
        },
        "headersHelper": "echo '{}'",
    }
    draft["family"]["agents"]["mcps"] = [entry]
    assert mcp_issues(put(client, draft)) == []
    saved = client.get(SHOWN).json()["family"]["agents"]["mcps"][0]
    assert saved["oauth"] == entry["oauth"] and saved["headersHelper"] == "echo '{}'"


def test_a_harness_http_server_can_have_them_too(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [
        {
            "id": "notion",
            "managedBy": "harness",
            "transport": "http",
            "command": "npx",
            "url": "http://127.0.0.1:3000/mcp",
            "oauth": {},
            "headersHelper": "get-headers",
        }
    ]
    assert mcp_issues(put(client, draft)) == []


@pytest.mark.parametrize(
    "field", [("oauth", {"scopes": "read"}), ("headersHelper", "get-headers")]
)
def test_a_stdio_server_takes_its_credentials_from_its_environment(
    client, draft, field
) -> None:
    stdio = {
        "id": "files",
        "managedBy": "harness",
        "transport": "stdio",
        "command": "npx",
        field[0]: field[1],
    }
    draft["family"]["agents"]["mcps"] = [stdio]
    stdio_rule = (
        "stdio MCP servers take their credentials from serverEnv: "
        "only http servers sign in or use a headersHelper"
    )
    assert mcp_issues(put(client, draft), "files") == [(field[0], stdio_rule)]


def test_a_server_that_sends_its_own_authorization_does_not_sign_in(
    client, draft
) -> None:
    draft["family"]["agents"]["mcps"] = [
        {**EXTERNAL, "clientHeaders": ["authorization"], "oauth": {"scopes": "a"}}
    ]
    draft["secrets"] = {
        "mcps": {"root": {"notion": {"clientHeaders": {"authorization": "Bearer x"}}}}
    }
    own_header_rule = (
        "a server that sends its own Authorization header does not sign in: "
        "use one or the other"
    )
    assert mcp_issues(put(client, draft)) == [("oauth", own_header_rule)]


@pytest.mark.parametrize(
    ("oauth", "message"),
    [
        ({"callbackPort": 80}, "Input should be greater than or equal to 1024"),
        ({"callbackPort": 70000}, "Input should be less than or equal to 65535"),
        ({"clientId": " "}, "must not be blank"),
        ({"scopes": ""}, "must not be blank"),
        ({"authServerMetadataUrl": "http://example.com/m"}, "must be an https address"),
        ({"authServerMetadataUrl": "ftp://example.com/m"}, "must be an https address"),
        ({"authServerMetadataUrl": "not a url"}, "must be an https address"),
        ({"other": 1}, "This is not allowed here."),
    ],
)
def test_the_oauth_block_is_checked(client, draft, oauth, message) -> None:
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "oauth": oauth}]
    found = mcp_issues(put(client, draft))
    assert len(found) == 1 and found[0][1] == message, found


def test_a_metadata_address_on_this_machine_may_be_plain_http(client, draft) -> None:
    oauth = {"authServerMetadataUrl": "http://127.0.0.1:9000/meta"}
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "oauth": oauth}]
    assert mcp_issues(put(client, draft)) == []


def test_an_empty_headers_helper_is_refused(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "headersHelper": "  "}]
    assert mcp_issues(put(client, draft)) == [("headersHelper", "the command is empty")]


# ---- the client secret, and the sign-in files, in the keys folder --------------------------------------


def secret_file(scope: str = "drafts", mcp: str = "notion"):
    return config.KEYS_DIR / scope / NAME / "mcps" / "root" / f"{mcp}.json"


def sign_in_of(scope: str = "drafts", mcp: str = "notion"):
    """What the entry's file keeps of a sign-in (its `oauth` key), or None."""
    file = secret_file(scope, mcp)
    return json.loads(file.read_text()).get("oauth") if file.exists() else None


def keep_sign_in(scope: str, sign_in: dict, **values) -> None:
    secret_file(scope).parent.mkdir(parents=True, exist_ok=True)
    secret_file(scope).write_text(json.dumps({**values, "oauth": sign_in}))


def test_the_client_secret_is_kept_in_the_oauth_key(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "oauth": {"clientId": "abc"}}]
    draft["secrets"] = {"mcps": {"root": {"notion": {"oauthClientSecret": "s3cret"}}}}
    assert mcp_issues(put(client, draft)) == []
    assert json.loads(secret_file().read_text()) == {
        "oauth": {"clientSecret": "s3cret"}  # nothing else: an empty key is left out
    }
    got = client.get(SHOWN)
    assert got.json()["stored"]["mcps"]["root"]["notion"]["oauthClientSecret"] is True
    assert "s3cret" not in got.text
    asked = mcp_values(client, f"/api/families/{NAME}/agents/root/mcps/notion/values")
    assert asked["oauthClientSecret"] == "s3cret"


def test_the_client_secret_and_a_sign_in_share_the_oauth_key(client, draft) -> None:
    sign_in = {"url": EXTERNAL["url"], "tokens": {"access_token": "at-1"}}
    keep_sign_in("drafts", sign_in)
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "oauth": {"clientId": "abc"}}]
    draft["secrets"] = {"mcps": {"root": {"notion": {"oauthClientSecret": "s3cret"}}}}
    put(client, draft)
    assert json.loads(secret_file().read_text()) == {
        "oauth": {"clientSecret": "s3cret", **sign_in}
    }
    got = client.get(SHOWN)
    assert got.json()["stored"]["mcps"]["root"]["notion"]["oauthClientSecret"] is True
    asked = client.post(
        f"/api/families/{NAME}/agents/root/mcps/notion/values/oauth/clientSecret"
    )
    assert asked.json() == {"value": "s3cret"}
    assert (
        "at-1" not in got.text and "at-1" not in asked.text
    )  # the sign-in never comes


def test_removing_the_client_id_takes_the_secret_and_keeps_the_sign_in(
    client, draft
) -> None:
    sign_in = {"url": EXTERNAL["url"], "tokens": {"access_token": "at-1"}}
    keep_sign_in("drafts", sign_in)
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "oauth": {"clientId": "abc"}}]
    draft["secrets"] = {"mcps": {"root": {"notion": {"oauthClientSecret": "s3cret"}}}}
    put(client, draft)
    draft["family"]["agents"]["mcps"] = [EXTERNAL]
    put(client, draft)
    assert json.loads(secret_file().read_text()) == {"oauth": sign_in}


def test_a_client_secret_without_a_client_id_is_not_kept(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "oauth": {}}]
    draft["secrets"] = {"mcps": {"root": {"notion": {"oauthClientSecret": "s3cret"}}}}
    put(client, draft)
    assert not secret_file().exists()


def test_removing_the_client_id_removes_its_secret(client, draft) -> None:
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "oauth": {"clientId": "abc"}}]
    draft["secrets"] = {"mcps": {"root": {"notion": {"oauthClientSecret": "s3cret"}}}}
    put(client, draft)
    assert secret_file().exists()
    draft["family"]["agents"]["mcps"] = [EXTERNAL]
    put(client, draft)
    assert not secret_file().exists()


def test_saving_values_keeps_the_sign_in_and_never_sends_it(client, draft) -> None:
    kept = {"url": EXTERNAL["url"], "tokens": {"access_token": "at-1"}}
    keep_sign_in("drafts", kept)
    draft["family"]["agents"]["mcps"] = [{**EXTERNAL, "clientHeaders": ["X-Org"]}]
    draft["secrets"] = {"mcps": {"root": {"notion": {"clientHeaders": {"X-Org": "a"}}}}}
    put(client, draft)
    assert sign_in_of() == kept
    assert json.loads(secret_file().read_text())["clientHeaders"] == {"X-Org": "a"}
    assert "at-1" not in client.get(SHOWN).text  # the editor never sees a token


def test_removing_the_last_value_keeps_the_sign_in(client, draft) -> None:
    kept = {"url": EXTERNAL["url"], "tokens": {"access_token": "at-1"}}
    keep_sign_in("drafts", kept, clientHeaders={"X-Org": "a"})
    draft["family"]["agents"]["mcps"] = [EXTERNAL]  # the header name is gone
    draft["secrets"] = {}
    put(client, draft)
    assert json.loads(secret_file().read_text()) == {"oauth": kept}


@pytest.mark.parametrize(
    "mcps",
    [
        [],  # the entry is gone
        [{**EXTERNAL, "url": "https://mcp.example/other"}],  # it is at another address
        [
            {**EXTERNAL, "clientHeaders": ["Authorization"]}
        ],  # it sends its own credential
    ],
)
def test_a_sign_in_no_entry_can_use_is_removed_when_the_draft_is_saved(
    client, draft, mcps
) -> None:
    keep_sign_in("drafts", {"url": EXTERNAL["url"]})
    draft["family"]["agents"]["mcps"] = mcps
    draft["secrets"] = {
        "mcps": {"root": {"notion": {"clientHeaders": {"Authorization": "Bearer x"}}}}
    }
    put(client, draft)
    assert sign_in_of() is None


def test_fork_copies_promote_moves_and_delete_removes_the_sign_in(home) -> None:
    keep_sign_in("families", {"url": "x"})
    values.fork(NAME)  # a saved family opened for editing: its sign-ins go along
    assert sign_in_of("drafts") == {"url": "x"}
    keep_sign_in("drafts", {"url": "newer"})
    values.promote(
        NAME
    )  # saving: the draft's become the family's, the draft's are gone
    assert sign_in_of("families") == {"url": "newer"}
    assert not secret_file("drafts").exists()
    values.delete("family", NAME)
    assert not secret_file("families").exists()
