"""What a sign-in leaves, and how it is used afterwards: renewing, restarting, signing out, and where
requests may go."""

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest
from oauth_fake import Fake
from signing import NAME, drive, entry, fails, sign_in, target

from protean import config
from protean.runtime.mcp import client as mcp
from protean.runtime.mcp import oauth
from protean.runtime.mcp.failure import Failure


@pytest.fixture(autouse=True)
def workspace(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        config, "OAUTH_SIGNIN_TIMEOUT", 20
    )  # a test that waits for nobody ends
    return home


@pytest.fixture
def fake():
    with Fake() as served:
        yield served


def saved(t: oauth.Target) -> dict:
    return json.loads(oauth.path(t.key).read_text())["oauth"]


def edit(t: oauth.Target, **changes) -> None:
    whole = json.loads(oauth.path(t.key).read_text())
    whole["oauth"] = {**whole["oauth"], **changes}
    oauth.path(t.key).write_text(json.dumps(whole))


def restart() -> None:
    """Protean is closed and opened again: what the SDK held in memory is gone."""
    oauth._providers.clear()


def probe(fake: Fake, t: oauth.Target, folder: Path) -> mcp.Probed:
    return asyncio.run(mcp.probe(entry(fake), folder, {}, {}, oauth.auth_for(t)))


def reject(fake: Fake) -> None:
    """The server stops taking every token it issued (revoked there, or its memory is gone)."""
    for token in fake.tokens.values():
        token["expires"] = 0


# ---- using a sign-in ---------------------------------------------------------------------------------------


def test_a_server_that_was_never_signed_in_to_has_no_auth(fake: Fake) -> None:
    t = target(entry(fake))
    assert oauth.auth_for(t) is None
    assert oauth.status(t) == {"state": "signed-out", "scope": None, "expiresAt": None}


def test_the_status_of_a_sign_in(tmp_path: Path, fake: Fake) -> None:
    t, _ = sign_in(fake, tmp_path)
    assert oauth.status(t)["state"] == "signed-in"
    edit(t, expiresAt=time.time() - 5)  # it ended, but there is a refresh token
    assert oauth.status(t)["state"] == "signed-in"
    tokens = saved(t)["tokens"]
    edit(t, tokens={k: v for k, v in tokens.items() if k != "refresh_token"})
    assert oauth.status(t)["state"] == "expired"  # nothing to renew it with


def test_a_token_that_has_ended_is_renewed_after_a_restart(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    before = saved(t)
    edit(t, expiresAt=time.time() - 10)
    restart()
    assert probe(fake, t, tmp_path).tools == ["alpha"]
    assert (
        fake.refreshes == 1
    )  # at the server's token endpoint, which is not at <server>/token
    after = saved(t)
    assert after["tokens"]["access_token"] != before["tokens"]["access_token"]
    assert after["tokens"]["refresh_token"] != before["tokens"]["refresh_token"]
    assert after["expiresAt"] > time.time()
    restart()  # and again, with the refresh token that replaced the first
    assert probe(fake, t, tmp_path).tools == ["alpha"]
    assert fake.refreshes == 1 and not fake.reused  # the new token had not ended


def test_what_a_restart_loses_is_read_back(tmp_path: Path, fake: Fake) -> None:
    t, _ = sign_in(fake, tmp_path)
    ends = saved(t)["expiresAt"]
    restart()
    context = oauth.shared(t).context
    assert context.token_expiry_time == ends
    assert str(context.oauth_metadata.token_endpoint) == f"{fake.issuer}/oauth/token"


def test_connections_that_share_a_server_renew_once(tmp_path: Path, fake: Fake) -> None:
    t, _ = sign_in(fake, tmp_path)
    edit(t, expiresAt=time.time() - 10)
    restart()

    async def three() -> list[mcp.Probed]:
        auth = oauth.auth_for(t)
        server = entry(fake)
        return await asyncio.gather(
            *(mcp.probe(server, tmp_path, {}, {}, auth) for _ in range(3))
        )

    assert [p.tools for p in asyncio.run(three())] == [["alpha"]] * 3
    assert (
        fake.refreshes == 1 and not fake.reused
    )  # one rotating refresh token, used once


def test_a_token_the_server_rejects_is_renewed_and_the_connection_made_again(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    old = saved(t)["tokens"]["access_token"]
    reject(fake)  # the clock says it is good; the server says it is not
    assert probe(fake, t, tmp_path).tools == ["alpha"]
    assert fake.refreshes == 1
    assert saved(t)["tokens"]["access_token"] != old


def test_a_sign_in_that_cannot_be_renewed_says_to_sign_in_again(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    reject(fake)
    for refresh in fake.refresh.values():
        refresh["used"] = True  # the server no longer takes the refresh token
    with pytest.raises(Failure) as caught:
        probe(fake, t, tmp_path)
    assert caught.value.field == "oauth"
    assert caught.value.message == "This server needs a sign-in."
    assert oauth.status(t)["state"] == "signed-out"  # the dead tokens are gone


def test_a_scope_the_entry_leaves_out_is_said_not_asked_for(tmp_path: Path) -> None:
    with Fake(needs="write") as fake:
        t, _ = sign_in(fake, tmp_path, oauth={"scopes": "read write"})
        fake.needs = (
            "admin"  # now an operation wants more than the entry lets be asked for
        )
        server = entry(fake, oauth={"scopes": "read write"})
        t = target(server)
        with pytest.raises(Failure) as caught:
            asyncio.run(mcp.probe(server, tmp_path, {}, {}, oauth.auth_for(t)))
        assert caught.value.field == "oauth"
        assert caught.value.message == (
            "The server asks for admin, which oauth.scopes leaves out: "
            "add it there, then sign in again."
        )


def test_more_scope_is_asked_for_by_adding_to_what_was_granted(tmp_path: Path) -> None:
    with Fake(challenge_scope="read") as fake:
        t, _ = sign_in(fake, tmp_path)
        assert saved(t)["tokens"]["scope"] == "read"
        fake.needs = "write"  # now an operation wants more
        fake.challenge_scope = "write"
        started = time.monotonic()
        with pytest.raises(
            Failure
        ) as caught:  # nobody is here: it is said, not waited for
            probe(fake, t, tmp_path)
        assert time.monotonic() - started < 5
        assert caught.value.field == "oauth"
        assert caught.value.message == (
            "The sign-in is no longer enough: sign in again. It asks for: read write."
        )
        events = asyncio.run(drive(t, entry(fake), tmp_path, fake))
        assert (
            events[0][1]["scope"] == "read write"
        )  # what was granted, and what is wanted
        assert events[-1][0] == "done"
        assert saved(t)["tokens"]["scope"] == "read write"
        assert probe(fake, t, tmp_path).tools == ["alpha"]


# ---- the entry changes, or the sign-in ends ----------------------------------------------------------------


def test_a_sign_in_made_for_another_address_does_not_count(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    moved = target(entry(fake, url=fake.url + "/other"))
    assert oauth.auth_for(moved) is None
    assert not oauth.path(t.key).exists()  # and it is removed


def test_signing_out_revokes_and_forgets(tmp_path: Path, fake: Fake) -> None:
    t, _ = sign_in(fake, tmp_path)
    refresh = saved(t)["tokens"]["refresh_token"]
    asyncio.run(oauth.sign_out(t))
    assert fake.revoked == [refresh]
    assert not oauth.path(t.key).exists() and oauth.auth_for(t) is None


def test_the_folders_a_sign_out_leaves_empty_are_removed(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    mine = oauth.path(t.key).parents[2]  # keys/<drafts|families>/<name>
    other = mine / "hooks" / "root" / "h.json"
    other.parent.mkdir(parents=True)
    other.write_text("{}")  # a value file of another kind stays, and so do its folders
    asyncio.run(oauth.sign_out(t))
    assert not (mine / "mcps").exists() and other.exists()
    other.unlink()
    other.parent.rmdir()
    other.parent.parent.rmdir()
    t, _ = sign_in(fake, tmp_path)
    asyncio.run(oauth.sign_out(t))
    assert not mine.exists() and mine.parent.exists()


def test_signing_out_leaves_the_values_of_the_entry(tmp_path: Path, fake: Fake) -> None:
    t, _ = sign_in(fake, tmp_path)
    whole = json.loads(oauth.path(t.key).read_text())
    oauth.path(t.key).write_text(
        json.dumps({**whole, "clientHeaders": {"X-Team": "a"}})
    )
    asyncio.run(oauth.sign_out(t))
    assert json.loads(oauth.path(t.key).read_text()) == {
        "clientHeaders": {"X-Team": "a"}
    }


def test_a_token_refresh_keeps_the_values_of_the_entry(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    whole = json.loads(oauth.path(t.key).read_text())
    oauth.path(t.key).write_text(json.dumps({**whole, "serverEnv": {"TOKEN": "x"}}))
    edit(t, expiresAt=time.time() - 10)
    restart()
    assert probe(fake, t, tmp_path).tools == ["alpha"] and fake.refreshes == 1
    kept = json.loads(oauth.path(t.key).read_text())
    assert kept["serverEnv"] == {
        "TOKEN": "x"
    }  # written again, with the values around it
    assert kept["oauth"]["expiresAt"] > time.time()


def test_the_client_secret_beside_a_sign_in_is_left_alone_by_it(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    whole = json.loads(oauth.path(t.key).read_text())
    whole["oauth"]["clientSecret"] = "s3cret"
    oauth.path(t.key).write_text(json.dumps(whole))
    edit(t, expiresAt=time.time() - 10)  # a renewal writes the sign-in again
    restart()
    assert probe(fake, t, tmp_path).tools == ["alpha"] and fake.refreshes == 1
    assert (
        json.loads(oauth.path(t.key).read_text())["oauth"]["clientSecret"] == "s3cret"
    )
    asyncio.run(oauth.sign_out(t))
    assert json.loads(oauth.path(t.key).read_text()) == {
        "oauth": {"clientSecret": "s3cret"}  # the person's, not a sign-in: it stays
    }
    assert oauth.read(t) is None
    assert oauth.path(t.key).exists()  # and reading it did not drop it


def test_signing_out_goes_on_when_the_server_cannot_be_told(tmp_path: Path) -> None:
    with Fake(revoke=False) as fake:
        t, _ = sign_in(fake, tmp_path)
        asyncio.run(oauth.sign_out(t))
        assert fake.revoked == [] and not oauth.path(t.key).exists()


def test_a_family_folder_that_is_replaced_drops_its_auths(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    oauth.auth_for(t)
    assert oauth._providers
    oauth.forget("draft", NAME)
    assert not oauth._providers


def family_with(url: str, **entry_fields) -> dict:
    mcp_entry = {"id": "notion", "managedBy": "external", "url": url, **entry_fields}
    return {"agents": {"id": "root", "mcps": [mcp_entry], "sub-agents": []}}


def test_sign_ins_that_no_entry_can_use_are_removed(tmp_path: Path, fake: Fake) -> None:
    t, _ = sign_in(fake, tmp_path)
    oauth.prune("draft", NAME, family_with(fake.url))  # nothing changed
    assert oauth.path(t.key).exists()
    oauth.prune("draft", NAME, family_with(fake.url + "/new"))  # another address
    assert not oauth.path(t.key).exists()
    assert not oauth.path(t.key).parents[1].exists()  # and the empty folders with it


@pytest.mark.parametrize(
    "family",
    [
        {"agents": {"id": "root", "mcps": [], "sub-agents": []}},  # the entry is gone
        family_with("URL", clientHeaders=["Authorization"]),  # it sends its own
    ],
)
def test_prune_removes_the_sign_in_of_an_entry_that_cannot_use_it(
    tmp_path: Path, fake: Fake, family: dict
) -> None:
    t, _ = sign_in(fake, tmp_path)
    text = json.dumps(family).replace("URL", fake.url)
    oauth.prune("draft", NAME, json.loads(text))
    assert not oauth.path(t.key).exists()


def test_a_sign_in_file_that_is_not_json_is_as_good_as_none(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    oauth.path(t.key).write_text("not json")
    assert oauth.status(t)["state"] == "signed-out"
    assert oauth.auth_for(t) is None


def test_the_tokens_are_what_messages_must_not_show(tmp_path: Path, fake: Fake) -> None:
    t, _ = sign_in(fake, tmp_path)
    found = oauth.secrets_of(replace(t, client_secret="s3cret-value"))
    tokens = saved(t)["tokens"]
    assert tokens["access_token"] in found and tokens["refresh_token"] in found
    assert "s3cret-value" in found


def test_a_failed_sign_in_message_is_an_app_error_with_a_code(tmp_path: Path) -> None:
    with Fake(dcr=False) as fake:  # nothing to register with, no client id given
        server = entry(fake)
        failed = fails(drive(target(server), server, tmp_path, fake))
        assert failed.code == "sign_in_failed"


# ---- where requests may go -----------------------------------------------------------------------------------


def guard(server: str, asked: str) -> None:
    check = oauth.request_guard(server)
    asyncio.run(check(httpx2.Request("GET", asked)))


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ("http://1.1.1.9/token", "1.1.1.9 is plain http"),
        ("https://169.254.169.254/latest/meta-data", "on this machine's network"),
        ("https://127.0.0.1:9530/api/drafts", "on this machine's network"),
        ("https://10.0.0.5/register", "on this machine's network"),
        ("https://[::1]/token", "on this machine's network"),
    ],
)
def test_a_public_server_cannot_send_protean_into_the_network(
    asked: str, why: str
) -> None:
    with pytest.raises(oauth.Blocked) as caught:
        guard("https://8.8.8.8/mcp", asked)
    assert why in str(caught.value)


def test_the_headers_go_to_the_servers_own_address_and_never_authorization() -> None:
    sent = oauth.sending({"X-Proxy": "p", "Authorization": "Bearer x"})
    try:
        check = oauth.request_guard("https://8.8.8.8/mcp")
        own = httpx2.Request(
            "GET", "https://8.8.8.8/.well-known/oauth-protected-resource"
        )
        other = httpx2.Request("GET", "https://1.1.1.1/oauth/token")
        asyncio.run(check(own))
        asyncio.run(check(other))
    finally:
        oauth.stop_sending(sent)
    assert own.headers["x-proxy"] == "p" and "authorization" not in own.headers
    assert "x-proxy" not in other.headers  # a key in a header is not for a third party


@pytest.mark.parametrize(
    "asked",
    [
        "https://8.8.8.8/mcp",  # the server itself
        "https://1.1.1.1/oauth/token",  # a public sign-in server
    ],
)
def test_what_a_public_server_may_ask_of_the_network(asked: str) -> None:
    guard("https://8.8.8.8/mcp", asked)


def test_a_sign_in_is_not_done_over_plain_http_even_to_the_servers_own_address() -> (
    None
):
    with pytest.raises(oauth.Blocked) as caught:
        guard("http://8.8.8.8/mcp", "http://8.8.8.8/mcp")
    assert "8.8.8.8 is plain http" in str(caught.value)


def test_a_server_on_this_machine_may_use_a_sign_in_server_on_it() -> None:
    guard("http://127.0.0.1:3000/mcp", "http://127.0.0.1:4000/oauth/token")
    guard("http://127.0.0.1:3000/mcp", "https://10.0.0.5/token")
    with pytest.raises(oauth.Blocked):
        guard(
            "http://127.0.0.1:3000/mcp", "http://1.1.1.9/token"
        )  # plain http, far away


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>1</script>",
        "file:///etc/passwd",
        "http://example.com/authorize",
        "https:///nohost",
        "https://ok.example/authorize\r\nSet-Cookie: x=1",
        "https://ok.example/" + "a" * 5000,
    ],
)
def test_an_address_a_browser_must_not_be_sent_to(url: str) -> None:
    with pytest.raises(oauth.SignInError):
        oauth._check_url(url)


@pytest.mark.parametrize(
    "url", ["https://auth.example/authorize?x=1", "http://localhost:8080/authorize"]
)
def test_an_address_a_browser_may_be_sent_to(url: str) -> None:
    oauth._check_url(url)
