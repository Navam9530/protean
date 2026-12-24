"""Signing in with GitHub: the device flow as a stream, what the token file keeps, and signing out."""

import itertools
import json
import stat
import time
from pathlib import Path

import httpx2
import httpx2_respx
import pytest
from helpers import parse_events, run

from protean.core import profile
from protean.core.errors import AppError
from protean.github import tokens
from protean.github.oauth import DEVICE_CODE_URL, TOKEN_URL, USER_URL
from protean.modules.account import github_login as login

DEVICE = {
    "device_code": "dev-123",
    "user_code": "ABCD-1234",
    "verification_uri": "https://github.com/login/device",
    "expires_in": 900,
    "interval": 0,
}
TOKEN = "gho_supersecrettoken"
PENDING = httpx2.Response(200, json={"error": "authorization_pending"})
GRANTED = httpx2.Response(200, json={"access_token": TOKEN, "scope": "public_repo"})
EXPIRING = httpx2.Response(
    200,
    json={
        "access_token": TOKEN,
        "scope": "public_repo",
        "token_type": "bearer",
        "expires_in": 28800,
        "refresh_token": "ghr_refreshtoken",
        "refresh_token_expires_in": 15897600,
    },
)
USER = {"login": "navateja", "avatar_url": "https://avatars.githubusercontent.com/u/1"}
CODE = (
    "code",
    {
        "userCode": "ABCD-1234",
        "verificationUri": "https://github.com/login/device",
        "expiresIn": 900,
    },
)


def then_pending(*first: httpx2.Response):
    """Scripted poll results, then authorization_pending forever (the stream keeps polling)."""
    return itertools.chain(first, itertools.repeat(PENDING))


def mock_github(
    m: httpx2_respx.MockRouter, polls: list[httpx2.Response], user: dict = USER
) -> dict[str, httpx2_respx.Route]:
    return {
        "device": m.post(DEVICE_CODE_URL).respond(json=DEVICE),
        "token": m.post(TOKEN_URL).mock(side_effect=then_pending(*polls)),
        "user": m.get(USER_URL).respond(json=user),
    }


def sign_in(client) -> list[tuple[str, dict]]:
    """The events of a sign-in, read to its end (the person approves it as soon as GitHub is asked)."""
    r = client.post("/api/profile/github/sign-in")
    assert r.status_code == 200
    return parse_events(r.text)


def failure(events: list[tuple[str, dict]]) -> dict:
    assert events[-1][0] == "error", events
    return events[-1][1]


def test_happy_path(client, home: Path) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        routes = mock_github(m, [PENDING, PENDING, GRANTED])
        events = sign_in(client)

    assert events == [
        CODE,
        (
            "done",
            {
                "profile": {
                    "owner": "navateja",
                    "source": "github",
                    "avatarUrl": USER["avatar_url"],
                }
            },
        ),
    ]
    assert routes["token"].call_count == 3
    assert (
        routes["user"].calls.last.request.headers["authorization"] == f"Bearer {TOKEN}"
    )

    token_file = home / "keys" / "github.json"
    assert json.loads(token_file.read_text()) == {
        "access_token": TOKEN,
        "scope": "public_repo",
    }  # a token that never ends has no end to keep
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE((home / "keys").stat().st_mode) == 0o700

    # The token must never be exposed through the API.
    assert TOKEN not in client.get("/api/profile").text
    assert client.get("/api/profile").json()["owner"] == "navateja"


def test_a_token_that_ends_is_kept_with_its_refresh_token_and_when_they_end(
    client, home: Path
) -> None:
    before = time.time()
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [EXPIRING])
        assert sign_in(client)[-1][0] == "done"

    saved = json.loads((home / "keys" / "github.json").read_text())
    assert (
        saved["access_token"] == TOKEN and saved["refresh_token"] == "ghr_refreshtoken"
    )
    assert before + 28800 <= saved["expires_at"] <= time.time() + 28800
    assert before + 15897600 <= saved["refresh_expires_at"] <= time.time() + 15897600
    assert "ghr_refreshtoken" not in client.get("/api/profile").text


def test_the_code_comes_first_and_asks_for_public_repo(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        routes = mock_github(m, [])
        events = run_until_code(m)
        body = routes["device"].calls.last.request.content.decode()
    assert events == CODE
    assert "client_id=Ov23licFzZUlfSOQC8iY" in body
    assert "scope=public_repo" in body


def run_until_code(m) -> tuple[str, dict]:
    """The first event of a sign-in, with the stream closed after it (the person went away)."""

    async def go():
        stream = login.sign_in()
        first = await anext(stream)
        await stream.aclose()
        return first

    return run(go())


def test_a_second_sign_in_while_one_goes_on_is_busy(client) -> None:
    async def go():
        stream = login.sign_in()
        await anext(stream)  # the first is waiting for the person
        with pytest.raises(AppError) as caught:
            await anext(login.sign_in())
        await stream.aclose()
        return caught.value

    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [])
        error = run(go())
    assert error.code == "busy"


def test_closing_the_stream_ends_the_sign_in(client) -> None:
    async def go():
        stream = login.sign_in()
        await anext(stream)
        assert login._going
        await stream.aclose()  # the dialog was closed
        return login._going

    with httpx2_respx.mock(assert_all_called=False) as m:
        routes = mock_github(m, [])
        assert run(go()) is False
        polled = routes["token"].call_count
    assert polled == 0  # nothing went on polling for a person who is gone


def test_slow_down_is_handled(client) -> None:
    slow = httpx2.Response(200, json={"error": "slow_down", "interval": 0})
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [slow, GRANTED])
        assert sign_in(client)[-1][0] == "done"


def test_denied(client, home: Path) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [httpx2.Response(200, json={"error": "access_denied"})])
        events = sign_in(client)
    assert failure(events)["code"] == "login_denied"
    assert not (home / "keys" / "github.json").exists()
    assert client.get("/api/profile").json()["source"] is None  # still no choice made


def test_expired(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [httpx2.Response(200, json={"error": "expired_token"})])
        assert failure(sign_in(client))["code"] == "login_expired"


def test_unknown_github_error_is_reported(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(
            m, [httpx2.Response(200, json={"error": "incorrect_client_credentials"})]
        )
        error = failure(sign_in(client))
    assert error["code"] == "github_error"
    assert "incorrect_client_credentials" in error["message"]


def test_can_retry_after_denied(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [httpx2.Response(200, json={"error": "access_denied"}), GRANTED])
        assert failure(sign_in(client))["code"] == "login_denied"
        assert sign_in(client)[-1][0] == "done"


def test_device_flow_disabled_is_an_error_event(client, caplog) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        m.post(DEVICE_CODE_URL).respond(
            json={
                "error": "device_flow_disabled",
                "error_description": "Device Flow must be enabled",
            }
        )
        events = sign_in(client)
    assert events == [
        (
            "error",
            {
                "code": "github_error",
                # GitHub's words and then its own code: the words alone do not say what to look up
                "message": "Device Flow must be enabled (device_flow_disabled)",
            },
        )
    ]
    assert "device_flow_disabled" in caplog.text  # and the log has it too


def test_github_unreachable(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        m.post(DEVICE_CODE_URL).mock(side_effect=httpx2.ConnectError("boom"))
        assert failure(sign_in(client))["code"] == "github_unreachable"


def test_transient_poll_failures_are_retried(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [httpx2.Response(502), httpx2.Response(503), GRANTED])
        assert sign_in(client)[-1][0] == "done"


def test_a_connection_that_stays_down_is_given_up_on(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [httpx2.Response(502)] * 5)
        error = failure(sign_in(client))
    assert error == {
        "code": "github_unreachable",
        "message": "Lost connection to GitHub.",
    }


def test_already_signed_in(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [GRANTED])
        sign_in(client)
        events = sign_in(client)
    assert failure(events)["code"] == "already_signed_in"


def test_token_without_scope_is_asked_again(client, home) -> None:
    """A token from before scopes were requested cannot publish: sign in again to upgrade."""
    (home / "keys").mkdir(exist_ok=True)
    (home / "keys" / "github.json").write_text(
        json.dumps({"access_token": "gho_old", "scope": ""})
    )
    (home / "profile.json").write_text(
        json.dumps({"source": "github", "github_login": "navateja"})
    )
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [])
        assert run_until_code(m) == CODE


def stored(home: Path, **fields) -> None:
    """A signed-in profile and a stored token with these fields."""
    (home / "keys").mkdir(exist_ok=True)
    token = {"access_token": "at-old", "scope": "public_repo", **fields}
    (home / "keys" / "github.json").write_text(json.dumps(token))
    (home / "profile.json").write_text(
        json.dumps({"source": "github", "github_login": "navateja"})
    )
    profile.reset_cache()
    tokens.reset_cache()


def test_a_token_that_ended_but_can_be_renewed_is_still_a_sign_in(client, home) -> None:
    now = time.time()
    stored(home, refresh_token="rt", expires_at=now - 10, refresh_expires_at=now + 3600)
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [])
        assert failure(sign_in(client))["code"] == "already_signed_in"


def test_a_sign_in_that_ended_for_good_is_asked_again(client, home) -> None:
    now = time.time()
    stored(home, refresh_token="rt", expires_at=now - 10, refresh_expires_at=now - 5)
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [GRANTED])
        events = sign_in(client)  # nothing was left to renew it with
    assert events[-1][0] == "done"
    assert (
        json.loads((home / "keys" / "github.json").read_text())["access_token"] == TOKEN
    )


def test_skip_is_refused_when_signed_in(client) -> None:
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [GRANTED])
        sign_in(client)
    assert client.post("/api/profile/skip-github").status_code == 409


def test_logout_reverts_to_hostname_and_deletes_token(client, home: Path) -> None:
    owner = client.post("/api/profile/skip-github").json()[
        "owner"
    ]  # local owner captured first
    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [GRANTED])
        sign_in(client)
    assert (home / "keys" / "github.json").exists()

    out = client.post("/api/profile/github/sign-out")
    assert out.status_code == 200
    assert out.json() == {
        "owner": owner,
        "source": "hostname",
        "avatarUrl": None,
    }
    assert not (home / "keys" / "github.json").exists()


def test_logout_when_signed_out_is_harmless(client) -> None:
    assert client.post("/api/profile/github/sign-out").status_code == 200


def test_login_survives_restart(home: Path, client) -> None:
    from fastapi.testclient import TestClient

    from protean.app import create_app

    with httpx2_respx.mock(assert_all_called=False) as m:
        mock_github(m, [GRANTED])
        sign_in(client)
    with TestClient(create_app(), base_url="http://localhost") as restarted:
        assert restarted.get("/api/profile").json()["owner"] == "navateja"


def test_the_polling_routes_are_gone(client) -> None:
    """The UI is told by the stream; there is nothing to poll or to cancel."""
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/profile/github/sign-in" in paths
    assert "/api/profile/github/status" not in paths
    assert "/api/profile/github/cancel" not in paths


def test_cross_site_post_is_blocked(client) -> None:
    r = client.post(
        "/api/profile/github/sign-out", headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden_origin"
    assert (
        client.post(
            "/api/profile/github/sign-out", headers={"Origin": "http://localhost:9530"}
        ).status_code
        == 200
    )


def test_unknown_host_is_rejected(client) -> None:
    assert (
        client.get("/api/profile", headers={"Host": "evil.example"}).status_code == 400
    )
