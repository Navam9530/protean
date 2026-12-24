"""Signing in to an MCP server, from the person's click to the token on disk, against a fake server."""

import asyncio
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
import pytest
from helpers import free_port
from oauth_fake import Fake
from signing import NAME, drive, entry, fails, query, sign_in, target

from protean import config
from protean.core.errors import BUSY, SIGN_IN_FAILED, AppError
from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime import processes
from protean.runtime.mcp import client as mcp
from protean.runtime.mcp import oauth, signin

SERVER = Path(__file__).parent / "servers" / "oauth_server.py"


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


# ---- the ways a client is known to the server -------------------------------------------------------------


def test_signing_in_by_registering_the_client(tmp_path: Path, fake: Fake) -> None:
    t, events = sign_in(fake, tmp_path)
    assert [name for name, _ in events] == ["url", "done"]
    url, done = events[0][1], events[1][1]
    assert done["state"] == "signed-in" and done["tools"] == 1
    asked = query(url["authorizationUrl"])
    assert asked["response_type"] == "code" and asked["code_challenge_method"] == "S256"
    assert asked["resource"] == fake.url  # the token is for this server only
    assert asked["redirect_uri"] == url["redirectUri"]
    assert url["redirectUri"].startswith("http://localhost:")
    assert ("POST", "/register") in fake.log
    saved = json.loads(oauth.path(t.key).read_text())["oauth"]
    assert saved["url"] == fake.url
    assert saved["tokens"]["access_token"].startswith("at-")
    assert saved["client"]["client_id"].startswith("client-")
    assert saved["metadata"]["token_endpoint"] == f"{fake.issuer}/oauth/token"
    assert oauth.path(t.key).stat().st_mode & 0o777 == 0o600


def test_signing_in_with_the_metadata_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Fake(dcr=False, cimd=True) as fake:
        monkeypatch.setattr(config, "CLIENT_METADATA_URL", fake.document)
        # the SDK wants https for the document: the fake is plain http on this machine
        monkeypatch.setattr(
            "mcp.client.auth.oauth2.is_valid_client_metadata_url", lambda _: True
        )
        _, events = sign_in(fake, tmp_path)
        assert events[-1][0] == "done"
        assert query(events[0][1]["authorizationUrl"])["client_id"] == fake.document
        assert ("POST", "/register") not in fake.log  # nothing was registered


def test_without_a_document_a_server_that_wants_one_is_registered_with(
    tmp_path: Path,
) -> None:
    with Fake(
        dcr=True, cimd=True
    ) as fake:  # it would take a document, but there is none
        _, events = sign_in(fake, tmp_path)
        assert events[-1][0] == "done" and ("POST", "/register") in fake.log


def test_signing_in_with_the_client_the_person_registered(tmp_path: Path) -> None:
    port = free_port()
    with Fake(dcr=False, secret="s3cret") as fake:
        fake.clients["mine"] = [f"http://localhost:{port}/callback"]
        server = entry(fake, oauth={"clientId": "mine", "callbackPort": port})
        given = values.McpValues(oauth_client_secret="s3cret")
        t = target(server, given)
        events = asyncio.run(drive(t, server, tmp_path, fake, given))
        assert events[0][1]["redirectUri"] == f"http://localhost:{port}/callback"
        assert events[-1][0] == "done"
        assert ("POST", "/register") not in fake.log
        grant = [b for b in fake.token_asked if b["grant_type"] == "authorization_code"]
        assert grant[0]["client_id"] == "mine" and grant[0]["client_secret"] == "s3cret"
        saved = json.loads(oauth.path(t.key).read_text())["oauth"]
        assert (
            "client" not in saved
        )  # the entry says who the client is, the file does not


# ---- what is asked for ------------------------------------------------------------------------------


def test_the_entrys_headers_reach_the_sign_in_requests_of_its_own_server_only(
    tmp_path: Path, fake: Fake
) -> None:
    server = entry(fake, clientHeaders=["X-Proxy"])
    given = values.McpValues(client_headers={"X-Proxy": "p"})
    asyncio.run(drive(target(server, given), server, tmp_path, fake, given=given))
    metadata = [
        s
        for s in fake.seen
        if s[0] == "mcp" and s[2].startswith("/.well-known/oauth-protected-resource")
    ]
    assert metadata and all(s[3] == "p" for s in metadata)  # asked of the server itself
    elsewhere = [s for s in fake.seen if s[0] == "auth" and s[2] != "/authorize"]
    assert elsewhere and all(
        s[3] is None for s in elsewhere
    )  # the sign-in server is another address


def test_the_metadata_is_read_where_the_entry_says(tmp_path: Path) -> None:
    with Fake(metadata_path="/custom/meta", scopes=["a", "b"]) as fake:
        _, events = sign_in(
            fake,
            tmp_path,
            oauth={"authServerMetadataUrl": f"{fake.issuer}/custom/meta"},
        )
        assert events[-1][0] == "done"
        assert ("GET", "/custom/meta") in fake.log
        assert ("GET", "/.well-known/oauth-authorization-server") not in fake.log
        assert fake.last_asked()["scope"] == "a b"  # what that document lists


def test_a_scope_the_entry_pins_wins_over_the_document(tmp_path: Path) -> None:
    with Fake(metadata_path="/custom/meta", scopes=["a", "b"]) as fake:
        sign_in(
            fake,
            tmp_path,
            oauth={
                "authServerMetadataUrl": f"{fake.issuer}/custom/meta",
                "scopes": "a",
            },
        )
        assert fake.last_asked()["scope"] == "a"


def test_without_the_address_metadata_that_is_elsewhere_is_not_found(
    tmp_path: Path,
) -> None:
    with Fake(metadata_path="/custom/meta") as fake:
        server = entry(fake)
        failed = fails(drive(target(server), server, tmp_path, fake))
        assert failed.code == "sign_in_failed"


def test_only_the_scopes_the_entry_pins_are_asked_for(tmp_path: Path) -> None:
    with Fake(scopes=["read", "write", "offline_access"]) as fake:
        _, events = sign_in(fake, tmp_path, oauth={"scopes": "read"})
        asked = query(events[0][1]["authorizationUrl"])
        assert asked["scope"] == "read offline_access"  # so that it can be renewed
        assert asked["prompt"] == "consent"


def test_the_scopes_the_server_asks_for_are_asked_for(tmp_path: Path) -> None:
    with Fake(challenge_scope="write") as fake:
        _, events = sign_in(fake, tmp_path)
        assert query(events[0][1]["authorizationUrl"])["scope"] == "write"


def test_not_every_scope_the_server_has_is_asked_for(tmp_path: Path) -> None:
    with Fake(
        scopes=["read", "write", "admin"]
    ) as fake:  # it asks for nothing in particular
        _, events = sign_in(fake, tmp_path)
        assert "scope" not in query(events[0][1]["authorizationUrl"])


# ---- what stops a sign-in ---------------------------------------------------------------------------


def test_a_person_who_says_no(tmp_path: Path, fake: Fake) -> None:
    fake.denied = True
    server = entry(fake)
    failed = fails(drive(target(server), server, tmp_path, fake))
    assert (failed.code, failed.message) == (
        SIGN_IN_FAILED,
        "The sign-in server refused: access_denied",
    )
    assert oauth.status(target(server))["state"] == "signed-out"  # no token was issued


def test_an_answer_from_another_server_is_not_believed(tmp_path: Path) -> None:
    with Fake(iss="bad") as fake:
        server = entry(fake)
        failed = fails(drive(target(server), server, tmp_path, fake))
        assert failed.code == SIGN_IN_FAILED
        assert "did not work" in failed.message


def test_a_server_that_does_not_say_it_supports_pkce_is_refused(tmp_path: Path) -> None:
    with Fake(pkce=False) as fake:
        server = entry(fake)
        failed = fails(drive(target(server), server, tmp_path, fake))
        assert failed.message == (
            "The sign-in server does not say that it supports PKCE (S256), which MCP requires."
        )


def test_a_server_that_asks_for_no_sign_in(tmp_path: Path) -> None:
    with Fake(open_access=True) as fake:
        _, events = sign_in(fake, tmp_path)
        assert [name for name, _ in events] == ["done"]
        assert events[0][1]["state"] == "signed-out" and events[0][1]["tools"] == 1


def test_a_person_who_never_comes_back(
    tmp_path: Path, fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "OAUTH_SIGNIN_TIMEOUT", 0.5)
    server = entry(fake)

    async def nobody(_: dict) -> None:
        return None

    failed = fails(drive(target(server), server, tmp_path, fake, person=nobody))
    assert failed.message.startswith("The sign-in was not finished within ")
    assert not signin._open


def test_a_server_that_sends_its_own_authorization_does_not_sign_in(
    tmp_path: Path, fake: Fake
) -> None:
    server = entry(fake, headersHelper="""printf '{"Authorization": "Bearer x"}'""")
    failed = fails(drive(target(server), server, tmp_path, fake))
    assert failed.message == (
        "This server sends its own Authorization header, so it does not use a sign-in."
    )


# ---- the address Protean listens on -----------------------------------------------------------------


def test_the_listener_turns_away_what_is_not_the_browser_coming_back(
    tmp_path: Path, fake: Fake
) -> None:
    server = entry(fake)
    seen: list[int] = []

    async def probing(url: dict) -> None:
        port = int(urlsplit(url["redirectUri"]).port or 0)
        base = f"http://127.0.0.1:{port}"
        ask = lambda *a, **k: asyncio.to_thread(httpx2.request, *a, **k)
        other_path = await ask("GET", f"{base}/other?code=x")
        wrong_host = await ask(
            "GET", f"{base}/callback?code=x", headers={"host": "evil.example"}
        )
        wrong_method = await ask("POST", f"{base}/callback?code=x")
        seen.extend(r.status_code for r in (other_path, wrong_host, wrong_method))
        await asyncio.to_thread(
            fake.browser, url["authorizationUrl"]
        )  # the real answer

    events = asyncio.run(drive(target(server), server, tmp_path, fake, person=probing))
    assert seen == [404, 421, 404]  # none of them was taken for the answer
    assert events[-1][0] == "done"


def test_a_port_that_is_taken_is_said_so(tmp_path: Path, fake: Fake) -> None:
    import socket

    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        server = entry(fake, oauth={"callbackPort": port})
        failed = fails(drive(target(server), server, tmp_path, fake))
    assert failed.code == BUSY and f"Port {port} is in use" in failed.message


def test_the_address_the_browser_ended_at_can_be_pasted(
    tmp_path: Path, fake: Fake
) -> None:
    server = entry(fake)
    t = target(server)

    async def far_away(url: dict) -> None:  # the browser could not reach Protean
        out = await asyncio.to_thread(
            httpx2.get, url["authorizationUrl"], follow_redirects=False
        )
        signin.paste(t.key, out.headers["location"])

    events = asyncio.run(drive(t, server, tmp_path, fake, person=far_away))
    assert events[-1][0] == "done"


def test_something_else_cannot_be_pasted(tmp_path: Path, fake: Fake) -> None:
    server = entry(fake)
    t = target(server)

    async def confused(_: dict) -> None:
        wrong = AppError
        with pytest.raises(wrong) as caught:
            signin.paste(t.key, "https://example.com/other")
        assert "not the address the browser ended at" in caught.value.message
        signin.paste(t.key, "http://localhost:1/callback?error=access_denied")

    failed = fails(drive(t, server, tmp_path, fake, person=confused))
    assert failed.message == "The sign-in server refused: access_denied"


def test_a_paste_with_no_sign_in_going_on(fake: Fake) -> None:
    with pytest.raises(AppError) as caught:
        signin.paste(
            ("draft", NAME, "root", "none"), "http://localhost:1/callback?code=x"
        )
    assert caught.value.status_code == 404


# ---- one at a time, and ending ------------------------------------------------------------------------


def test_a_server_is_signed_in_to_by_one_person_at_a_time(
    tmp_path: Path, fake: Fake
) -> None:
    server = entry(fake)
    t = target(server)

    async def again(_: dict) -> None:
        with pytest.raises(AppError) as caught:
            async for _event in signin.sign_in(t, server, values.McpValues(), tmp_path):
                pass
        assert caught.value.code == BUSY
        await asyncio.to_thread(fake.browser, _["authorizationUrl"])

    events = asyncio.run(drive(t, server, tmp_path, fake, person=again))
    assert events[-1][0] == "done"


def test_a_closed_stream_ends_the_sign_in_and_frees_the_port(
    tmp_path: Path, fake: Fake
) -> None:
    server = entry(fake)
    t = target(server)

    async def walk_away() -> str:
        stream = signin.sign_in(t, server, values.McpValues(), tmp_path)
        event, data = await anext(stream)
        assert event == "url"
        await stream.aclose()
        return data["redirectUri"]

    redirect = asyncio.run(walk_away())
    assert not signin._open
    time.sleep(0.2)
    port = urlsplit(redirect).port
    with pytest.raises(httpx2.ConnectError):
        httpx2.get(f"http://127.0.0.1:{port}/callback?code=x")
    assert oauth.status(t)["state"] == "signed-out"  # nothing was signed in


def test_after_a_sign_in_the_server_can_be_reached_with_its_auth(
    tmp_path: Path, fake: Fake
) -> None:
    t, _ = sign_in(fake, tmp_path)
    auth = oauth.auth_for(t)
    assert auth is not None
    server = entry(fake)
    probed = asyncio.run(mcp.probe(server, tmp_path, {}, {}, auth))
    assert probed.tools == ["alpha"]
    assert oauth.status(t)["state"] == "signed-in"


# ---- a server that Protean starts ----------------------------------------------------------------------------


def test_a_server_protean_starts_is_started_for_the_sign_in_and_stopped_after(
    tmp_path: Path,
) -> None:
    mcp_port, auth_port = free_port(), free_port()
    server = McpEntry.model_validate(
        {
            "id": "notion",
            "managedBy": "harness",
            "transport": "http",
            "command": sys.executable,
            "args": [str(SERVER), str(mcp_port), str(auth_port)],
            "url": f"http://127.0.0.1:{mcp_port}/mcp",
        }
    )
    t = target(server)

    async def person(url: dict) -> None:
        await asyncio.to_thread(
            httpx2.get, url["authorizationUrl"], follow_redirects=True
        )

    events = asyncio.run(drive(t, server, tmp_path, None, person=person))
    assert [name for name, _ in events] == ["url", "done"]
    assert events[-1][1]["state"] == "signed-in" and events[-1][1]["tools"] == 1
    assert not processes._live  # the server it started is gone
    with pytest.raises(httpx2.ConnectError):
        httpx2.get(f"http://127.0.0.1:{mcp_port}/mcp")
