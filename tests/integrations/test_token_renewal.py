"""A GitHub token that ends: it is renewed before a call when it is about to end, once more when
GitHub rejects it, and a sign-in that cannot be renewed is over."""

import asyncio
import time
import urllib.parse

import httpx2
import httpx2_respx
import pytest
from helpers import run

from protean.core.errors import AppError
from protean.identity import profile, tokens
from protean.integrations.github import client
from protean.integrations.github.oauth import TOKEN_URL

API = "https://api.github.com/user"
RENEWED = {
    "access_token": "at-new",
    "token_type": "bearer",
    "scope": "public_repo",
    "expires_in": 28800,
    "refresh_token": "rt-new",
    "refresh_token_expires_in": 15897600,
}


@pytest.fixture(autouse=True)
def signed_in(home) -> None:
    profile.set_github("me", None)


def stored(ends_in: int = -10, refresh_ends_in: int = 3600) -> None:
    """The stored token: its access token ends `ends_in` seconds from now (a negative number: it
    has), its refresh token `refresh_ends_in` seconds from now."""
    tokens.save_token("at-old", "public_repo", "rt-old", ends_in, refresh_ends_in)


def api(m: httpx2_respx.MockRouter) -> httpx2_respx.Route:
    """The API: it takes the new token and rejects the old one."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        ok = request.headers.get("authorization") == "Bearer at-new"
        return httpx2.Response(200 if ok else 401, json={})

    return m.get(API).mock(side_effect=answer)


def call(auth: str = "required") -> httpx2.Response:
    return run(client.request("GET", "/user", auth=auth))  # ty: ignore[invalid-argument-type]


def test_a_token_that_is_fine_is_not_renewed() -> None:
    stored(ends_in=3600)
    with httpx2_respx.mock as m:
        renewal = m.post(TOKEN_URL).respond(json=RENEWED)
        m.get(API).respond(200, json={})
        assert call().status_code == 200
    assert renewal.call_count == 0


def test_a_token_about_to_end_is_renewed_before_the_call() -> None:
    stored(ends_in=10)  # less than the margin
    before = time.time()
    with httpx2_respx.mock as m:
        renewal = m.post(TOKEN_URL).respond(json=RENEWED)
        used = api(m)
        assert call().status_code == 200
    asked = urllib.parse.parse_qs(renewal.calls.last.request.content.decode())
    assert asked["grant_type"] == ["refresh_token"]
    assert asked["refresh_token"] == ["rt-old"]
    assert "client_secret" not in asked  # a device-flow token needs none
    assert used.call_count == 1  # the old token was never sent
    saved = tokens.load_token()
    assert saved is not None
    assert saved["access_token"] == "at-new" and saved["refresh_token"] == "rt-new"
    assert saved["scope"] == "public_repo"
    assert before + 28800 <= saved["expires_at"] <= time.time() + 28800


def test_a_renewal_that_leaves_the_scope_out_keeps_it() -> None:
    stored(ends_in=-10)
    without = {k: v for k, v in RENEWED.items() if k != "scope"}
    with httpx2_respx.mock as m:
        m.post(TOKEN_URL).respond(json=without)
        api(m)
        call()
    saved = tokens.load_token()
    assert saved is not None and saved["scope"] == "public_repo"


def test_a_rejected_token_is_renewed_once_and_the_call_made_again() -> None:
    stored(ends_in=3600)  # by the clock it is fine; GitHub says otherwise
    with httpx2_respx.mock as m:
        renewal = m.post(TOKEN_URL).respond(json=RENEWED)
        used = api(m)
        assert call().status_code == 200
    assert renewal.call_count == 1 and used.call_count == 2


def test_a_renewed_token_that_is_rejected_too_ends_the_sign_in() -> None:
    stored(ends_in=3600)
    with httpx2_respx.mock as m:
        renewal = m.post(TOKEN_URL).respond(json=RENEWED)
        m.get(API).respond(401, json={})  # nothing is ever taken
        with pytest.raises(AppError) as caught:
            call()
    assert caught.value.code == "not_signed_in"
    assert renewal.call_count == 1  # once, not in a loop
    assert tokens.load_token() is None and not profile.is_github()


def test_a_refresh_token_that_ended_ends_the_sign_in() -> None:
    stored(ends_in=-10)
    with httpx2_respx.mock as m:
        m.post(TOKEN_URL).respond(json={"error": "bad_refresh_token"})
        m.get(API).respond(200, json={})
        with pytest.raises(AppError) as caught:
            call()
    assert caught.value.code == "not_signed_in"
    assert tokens.load_token() is None and not profile.is_github()


def test_browsing_goes_on_without_a_sign_in_that_ended() -> None:
    stored(ends_in=-10, refresh_ends_in=-5)  # both have ended by the clock
    with httpx2_respx.mock as m:
        renewal = m.post(TOKEN_URL).respond(json=RENEWED)
        route = m.get(API).respond(200, json={})
        assert call(auth="optional").status_code == 200
    assert renewal.call_count == 0  # GitHub is not asked for a token that has ended
    assert "authorization" not in route.calls.last.request.headers
    assert tokens.load_token() is None


def test_github_down_while_renewing_keeps_the_sign_in() -> None:
    stored(ends_in=-10)
    with httpx2_respx.mock as m:
        m.post(TOKEN_URL).mock(side_effect=httpx2.ConnectError("boom"))
        with pytest.raises(AppError) as caught:
            call()
    assert caught.value.code == "github_unreachable"
    kept = tokens.load_token()
    assert kept is not None and kept["refresh_token"] == "rt-old"  # for the next call


def test_signing_out_while_a_renewal_is_asked_for_keeps_nothing() -> None:
    stored(ends_in=-10)

    def signed_out_meanwhile(request: httpx2.Request) -> httpx2.Response:
        tokens.delete_token()
        profile.clear_github()
        return httpx2.Response(200, json=RENEWED)

    with httpx2_respx.mock as m:
        m.post(TOKEN_URL).mock(side_effect=signed_out_meanwhile)
        m.get(API).respond(200, json={})
        with pytest.raises(AppError) as caught:
            call()
    assert caught.value.code == "not_signed_in"
    assert tokens.load_token() is None  # the new pair was not written back


def test_another_error_from_github_keeps_the_sign_in_and_says_so() -> None:
    stored(ends_in=-10)
    with httpx2_respx.mock as m:
        m.post(TOKEN_URL).respond(
            json={
                "error": "incorrect_client_credentials",
                "error_description": "Bad app",
            }
        )
        with pytest.raises(AppError) as caught:
            call()
    assert caught.value.code == "github_error" and "Bad app" in caught.value.message
    assert tokens.load_token() is not None


def test_two_calls_at_once_renew_once(monkeypatch: pytest.MonkeyPatch) -> None:
    stored(ends_in=-10)
    monkeypatch.setattr(client, "_renewing", asyncio.Lock())  # this test's loop

    async def both():
        return await asyncio.gather(
            client.request("GET", "/user", auth="required"),
            client.request("GET", "/user", auth="required"),
        )

    with httpx2_respx.mock as m:
        renewal = m.post(TOKEN_URL).respond(json=RENEWED)
        used = api(m)
        first, second = run(both())
    assert first.status_code == second.status_code == 200
    assert renewal.call_count == 1  # GitHub retires a refresh token when it is used
    assert used.call_count == 2


def test_a_token_that_never_ends_is_dropped_when_rejected() -> None:
    tokens.save_token("at-forever", "public_repo")  # an old token: no refresh token
    with httpx2_respx.mock as m:
        renewal = m.post(TOKEN_URL).respond(json=RENEWED)
        m.get(API).respond(401, json={})
        with pytest.raises(AppError) as caught:
            call()
    assert caught.value.code == "not_signed_in"
    assert renewal.call_count == 0 and tokens.load_token() is None


def test_what_the_clock_says_about_a_token() -> None:
    now = time.time()
    never = {"access_token": "a", "scope": ""}
    assert not tokens.expires_soon(never, 60) and not tokens.ended(never)
    assert not tokens.can_renew(never)
    live = {
        "refresh_token": "r",
        "expires_at": now + 3600,
        "refresh_expires_at": now + 99,
    }
    assert not tokens.expires_soon(live) and tokens.expires_soon(live, 7200)
    over = {"refresh_token": "r", "expires_at": now - 1, "refresh_expires_at": now + 99}
    assert (
        tokens.expires_soon(over) and tokens.can_renew(over) and not tokens.ended(over)
    )
    gone = {"refresh_token": "r", "expires_at": now - 1, "refresh_expires_at": now - 1}
    assert not tokens.can_renew(gone) and tokens.ended(gone)
