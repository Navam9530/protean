"""Signing in with ChatGPT, and using the sign-in, from the click to the connection on disk. OpenAI's
sign-in server is mocked; the browser is a plain request to the address Protean listens on."""

import asyncio
import base64
import hashlib
import json
import logging
import socket
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx2
import httpx2_respx
import pytest
from chatgpt_fake import (
    address,
    come_back,
    form,
    form_of,
    openai,
    query,
    tokens_answer,
)

from protean import config
from protean.core.errors import AppError
from protean.providers import chatgpt
from protean.providers import connections as store
from protean.providers import openai_oauth as oauth
from protean.providers.schemas import ApiKey, Connection, OAuth

Person = Callable[[dict], Awaitable[object]]
Events = list[tuple[str, dict]]


@pytest.fixture(autouse=True)
def workspace(home, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        config, "OAUTH_SIGNIN_TIMEOUT", 20
    )  # a test that waits for nobody ends
    yield home
    assert chatgpt._going is None and not chatgpt._renewing  # nothing is left going on


def profile_file() -> dict:
    path = config.PROFILE_FILE
    return json.loads(path.read_text()) if path.exists() else {}


def closed(port: int | None) -> bool:
    """Whether nothing listens on this machine's port any more."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except OSError:
        return True
    return False


def key_of(label: str = "Work", provider: str = "openai") -> Connection:
    return store.add(
        Connection(
            id=store.new_id(),
            provider=provider,
            label=label,
            credential=ApiKey(type="apiKey", key="sk-SECRET"),
        )
    )


def sign_in_of(
    label: str = "Home plan", *, expires_in: float = 3600, **more
) -> Connection:
    """A sign-in that was made before: tokens that end in `expires_in` seconds."""
    return store.add(
        Connection(
            id=store.new_id(),
            provider="openai",
            label=label,
            credential=OAuth(
                type="oauth",
                access="old-at",
                refresh="old-rt",
                expires_at=time.time() + expires_in,
                client_id="client-1",
                email="me@x.test",
                **more,
            ),
        )
    )


def ended_of(label: str = "Home plan", **more) -> Connection:
    """A sign-in that has ended, or was signed out: no tokens, and what says which account it was."""
    return store.add(
        Connection(
            id=store.new_id(),
            provider="openai",
            label=label,
            credential=OAuth(
                type="oauth",
                client_id="client-1",
                email="me@x.test",
                ended=True,
                **more,
            ),
        )
    )


def credential_of(connection_id: str) -> OAuth:
    held = store.get(connection_id).credential
    assert isinstance(held, OAuth)
    return held


async def drive(person: Person = come_back, **given) -> Events:
    """Sign in, doing at the address what `person` does (by default: coming back with the code)."""
    wanted = {"label": None, "background": False, "reconnect": None, **given}
    found: Events = []
    async for event in chatgpt.sign_in(**wanted):
        found.append(event)
        if event[0] == "url":
            await person(event[1])
    return found


def sign(person: Person = come_back, *, openai_says: dict | None = None, **given):
    """A sign-in that goes through: its events, and the token endpoint's route."""
    with httpx2_respx.mock as m:
        route = openai(m, **(openai_says or {}))
        events = asyncio.run(drive(person, **given))
    return events, route


def refuse(person: Person = come_back, *, openai_says: dict | None = None, **given):
    """A sign-in that ends in an error: the error, and the token endpoint's route."""
    with httpx2_respx.mock as m:
        route = openai(m, **(openai_says or {}))
        with pytest.raises(AppError) as caught:
            asyncio.run(drive(person, **given))
    return caught.value, route


def connection_of(events: Events) -> Connection:
    assert events[-1][0] == "done"
    return events[-1][1]["connection"]


# ---- a first sign-in ---------------------------------------------------------------------------------------
def test_a_first_sign_in_is_saved_and_the_host_id_is_made_for_it() -> None:
    assert "openai_host_id" not in profile_file()
    seen: dict[str, str] = {}

    async def person(info: dict) -> None:
        seen.update(query(info["authorizationUrl"]))
        seen["listener"] = info["redirectUri"]
        assert await come_back(info) == 200

    events, token = sign(person)
    assert [name for name, _ in events] == ["url", "done"]

    saved = connection_of(events)
    assert saved == store.connections()[0]  # what comes back is what was kept
    assert (saved.provider, saved.label) == ("openai", "ChatGPT (me@x.test)")
    held = saved.credential
    assert isinstance(held, OAuth)
    assert (held.access, held.refresh) == ("at-1", "rt-1")
    assert (held.client_id, held.email) == ("client-1", "me@x.test")
    assert held.background is False and held.ended is False and not held.signed_out
    assert held.subject == "user-1"  # who it is: what a later sign-in is compared with
    assert time.time() + 3500 < held.expires_at <= time.time() + 3600
    assert oct(config.MODELS_FILE.stat().st_mode & 0o777) == "0o600"

    # what OpenAI was asked: a first sign-in registers the app, from this installation
    assert seen["client_id"] == oauth.REGISTRATION_CLIENT_ID
    assert seen["agent_name_hint"] == "Protean"
    assert seen["ext_agent_host_id"] == f"urn:uuid:{profile_file()['openai_host_id']}"
    assert seen["redirect_uri"] == seen["listener"]
    assert urlsplit(seen["listener"]).hostname == "127.0.0.1"

    # the code was exchanged with the verifier whose hash the sign-in page was given
    sent = form(token)
    digest = hashlib.sha256(sent["code_verifier"].encode()).digest()
    assert (
        base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == seen["code_challenge"]
    )
    assert sent["client_id"] == "client-1" and sent["redirect_uri"] == seen["listener"]

    # and it is over: nothing listens, nothing is going on
    assert closed(urlsplit(seen["listener"]).port) and chatgpt._going is None


def test_the_host_id_stays_the_same_for_the_next_sign_in() -> None:
    seen: list[str] = []

    async def person(info: dict) -> None:
        seen.append(query(info["authorizationUrl"])["ext_agent_host_id"])
        await come_back(info)

    sign(person)
    sign(person)
    assert seen[0] == seen[1] == f"urn:uuid:{profile_file()['openai_host_id']}"


def test_background_runs_are_allowed_only_when_the_person_said_so() -> None:
    assert credential_of(connection_of(sign()[0]).id).background is False
    assert credential_of(connection_of(sign(background=True)[0]).id).background is True


def test_a_label_that_was_chosen_is_used_and_may_be_another_provider_s() -> None:
    key_of("Work plan", provider="anthropic")  # labels are unique within a provider
    assert connection_of(sign(label="Work plan")[0]).label == "Work plan"


def test_a_label_that_is_taken_is_refused_before_anything_is_started() -> None:
    key_of("Work plan")
    with httpx2_respx.mock, pytest.raises(AppError) as caught:
        asyncio.run(drive(label="work PLAN"))
    assert (caught.value.status_code, caught.value.code) == (409, "already_exists")
    assert (
        "openai_host_id" not in profile_file()
        and not config.MODELS_FILE.read_text().count("oauth")
    )


def test_the_default_label_is_made_unique() -> None:
    labels = [connection_of(sign()[0]).label for _ in range(3)]
    assert labels == [
        "ChatGPT (me@x.test)",
        "ChatGPT (me@x.test) 2",
        "ChatGPT (me@x.test) 3",
    ]


def test_an_account_without_an_email_is_just_chatgpt() -> None:
    saved = connection_of(sign(openai_says={"email": None})[0])
    assert saved.label == "ChatGPT" and credential_of(saved.id).email is None


# ---- a sign-in that does not go through ----------------------------------------------------------------------
def nothing_was_kept() -> None:
    assert store.connections() == [] or all(
        isinstance(c.credential, ApiKey) for c in store.connections()
    )


def test_the_person_saying_no_is_said() -> None:
    async def no(info: dict) -> None:
        await come_back(info, code=None, error="access_denied")

    failed, token = refuse(no)
    assert (failed.status_code, failed.code) == (422, "sign_in_failed")
    assert failed.message == "You did not allow the sign-in on ChatGPT."
    assert not token.called
    nothing_was_kept()


def test_another_refusal_is_in_openai_s_words_and_no_longer_than_200_characters() -> (
    None
):
    async def no(info: dict) -> None:
        await come_back(
            info, code=None, error="server_error", error_description="x" * 500
        )

    failed, _ = refuse(no)
    assert failed.message == "ChatGPT would not sign you in: " + "x" * 200


@pytest.mark.parametrize(
    "stray",
    [
        pytest.param(
            {"state": "not-this-one", "code": None, "error": "access_denied"},
            id="a refusal with another state",
        ),
        pytest.param(
            {"state": None, "code": None, "error": "access_denied"},
            id="a refusal with no state",
        ),
        pytest.param({"state": "", "code": "poison"}, id="a code with an empty state"),
        pytest.param(
            {"state": "not-this-one", "code": "poison"}, id="a code with another state"
        ),
    ],
)
def test_a_callback_that_is_not_for_this_sign_in_does_not_end_it(stray) -> None:
    """Anything on this machine can open the listener's address; only the browser that was sent from
    here knows the state. A stray that was taken would end the sign-in (the refusals) or be exchanged
    (the codes), and the real answer after it would find nobody."""

    async def person(info: dict) -> None:
        await come_back(info, **stray)
        await come_back(info)

    events, token = sign(person)
    assert events[-1][0] == "done" and token.call_count == 1
    assert form(token)["code"] != "poison"


def test_a_callback_without_a_code() -> None:
    async def empty(info: dict) -> None:
        await come_back(info, code=None)

    failed, token = refuse(empty)
    assert (failed.status_code, failed.code) == (422, "sign_in_failed")
    assert failed.message == "ChatGPT did not send a code. Try again."
    assert not token.called


def test_a_first_sign_in_that_does_not_say_which_client_openai_made() -> None:
    async def nameless(info: dict) -> None:
        await come_back(info, client_id=None)

    failed, token = refuse(nameless)
    assert "did not say which client" in failed.message and not token.called


def test_a_code_that_is_refused_is_said_in_openai_s_words_and_nothing_else() -> None:
    refused = httpx2.Response(
        400,
        json={
            "error": "invalid_request",
            "error_description": "Code expired.",
            "refresh_token": "LEAKED",
        },
    )
    failed, _ = refuse(openai_says={"token": refused})
    assert (failed.status_code, failed.code) == (422, "sign_in_failed")
    assert "Code expired. (invalid_request)" in failed.message
    assert "LEAKED" not in failed.message  # only what OpenAI said of the refusal
    nothing_was_kept()


def test_a_code_openai_will_not_honour_is_said_with_the_word_about_the_plan() -> None:
    refused = httpx2.Response(400, json={"error": "invalid_grant"})
    failed, _ = refuse(openai_says={"token": refused})
    assert (failed.status_code, failed.code) == (422, "sign_in_failed")
    assert failed.message.startswith("OpenAI would not sign you in: invalid_grant.")
    assert oauth.PLAN_HINT in failed.message and "OpenAI API key" in failed.message
    nothing_was_kept()


def test_tokens_that_do_not_let_protean_use_the_plan_are_refused() -> None:
    failed, _ = refuse(openai_says={"scope": "openid profile email"})
    assert failed.code == "sign_in_failed"
    assert "without allowing Protean to use your ChatGPT plan" in failed.message
    nothing_was_kept()


def test_an_answer_without_an_id_token_is_refused() -> None:
    failed, _ = refuse(openai_says={"id_token": None})
    assert failed.message == "The sign-in did not return an id token."
    nothing_was_kept()


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param({"nonce": "another-attempt"}, id="another attempt"),
        pytest.param({"aud": "another-client"}, id="another client"),
        pytest.param({"iss": "https://evil.example"}, id="another issuer"),
        pytest.param({"exp": int(time.time()) - 3600}, id="ended"),
    ],
)
def test_an_id_token_that_does_not_hold_is_refused_and_nothing_is_kept(claims) -> None:
    failed, _ = refuse(openai_says={"id_claims": claims})
    assert (failed.status_code, failed.code) == (422, "sign_in_failed")
    assert "at-1" not in failed.message and "rt-1" not in failed.message
    nothing_was_kept()


@pytest.mark.parametrize(
    "says",
    [
        pytest.param({"token": httpx2.Response(503, text="down")}, id="token 503"),
        pytest.param({"jwks": httpx2.Response(503, text="down")}, id="keys 503"),
    ],
)
def test_openai_not_answering_is_said_and_nothing_is_kept(says) -> None:
    failed, _ = refuse(openai_says=says)
    assert (failed.status_code, failed.code) == (502, "openai_unreachable")
    assert failed.message == "Could not reach OpenAI. Check your connection."
    nothing_was_kept()


def test_a_sign_in_that_is_not_finished_in_time(monkeypatch) -> None:
    monkeypatch.setattr(config, "OAUTH_SIGNIN_TIMEOUT", 0.3)
    ports: list[int | None] = []

    async def nobody(info: dict) -> None:
        ports.append(urlsplit(info["redirectUri"]).port)

    failed, token = refuse(nobody)
    assert (failed.status_code, failed.code) == (422, "sign_in_failed")
    assert failed.message == "The sign-in was not finished in time. Try again."
    assert closed(ports[0]) and not token.called


# ---- the address pasted -----------------------------------------------------------------------------------------
def test_the_address_the_browser_ended_at_can_be_pasted() -> None:
    async def far_away(info: dict) -> None:  # the browser was on another machine
        pasted = (
            address(info)
            .replace("127.0.0.1", "localhost")
            .replace(urlsplit(info["redirectUri"]).netloc.split(":")[1], "1")
        )
        chatgpt.paste(f"  {pasted}\n")

    events, token = sign(far_away)
    assert events[-1][0] == "done" and token.call_count == 1


def test_something_else_cannot_be_pasted() -> None:
    async def confused(info: dict) -> None:
        for text, said in [
            ("", "not the address the browser ended at"),
            (
                "https://example.com/other?code=x",
                "not the address the browser ended at",
            ),
            (
                "http://127.0.0.1:1/auth/callback",
                "not the address the browser ended at",
            ),
            (address(info, state="wrong"), "That address is not from this sign-in."),
            (address(info, state=None), "That address is not from this sign-in."),
        ]:
            with pytest.raises(AppError) as caught:
                chatgpt.paste(text)
            assert (caught.value.status_code, caught.value.code) == (
                422,
                "invalid_request",
            )
            assert said in caught.value.message
        chatgpt.paste(
            address(info, code=None, error="access_denied")
        )  # a refusal is an answer

    failed, _ = refuse(confused)
    assert failed.message == "You did not allow the sign-in on ChatGPT."


def test_a_paste_with_no_sign_in_going_on() -> None:
    with pytest.raises(AppError) as caught:
        chatgpt.paste("http://127.0.0.1:1/auth/callback?code=x&state=y")
    assert (caught.value.status_code, caught.value.code) == (404, "not_found")


# ---- one at a time, and ending ------------------------------------------------------------------------------------
def test_only_one_sign_in_goes_on_at_a_time() -> None:
    async def go():
        first = chatgpt.sign_in(label=None, background=False, reconnect=None)
        info = (await anext(first))[1]
        try:
            with pytest.raises(AppError) as caught:
                await anext(
                    chatgpt.sign_in(label=None, background=False, reconnect=None)
                )
        finally:
            await first.aclose()
        return info, caught.value

    info, busy = asyncio.run(go())
    assert (busy.status_code, busy.code) == (409, "busy")
    assert busy.message == "A sign-in with ChatGPT is already going on."
    assert closed(
        urlsplit(info["redirectUri"]).port
    )  # the first one ended with its stream


def test_closing_the_stream_ends_the_sign_in_and_another_can_start() -> None:
    async def go():
        events = chatgpt.sign_in(label=None, background=False, reconnect=None)
        info = (await anext(events))[1]
        assert chatgpt._going is not None
        await events.aclose()  # the browser tab was closed: the stream with it
        return info

    info = asyncio.run(go())
    assert chatgpt._going is None and closed(urlsplit(info["redirectUri"]).port)
    nothing_was_kept()
    assert connection_of(sign()[0]).label == "ChatGPT (me@x.test)"


# ---- signing in again --------------------------------------------------------------------------------------------
def test_signing_in_again_keeps_the_connection_and_asks_for_the_account_s_client() -> (
    None
):
    old = ended_of("Home plan", background=True)
    seen: dict[str, str] = {}

    async def person(info: dict) -> None:
        seen.update(query(info["authorizationUrl"]))
        await come_back(info, client_id=None)  # OpenAI need not say it again

    events, token = sign(person, reconnect=old.id, background=False)
    assert seen["client_id"] == "client-1" and seen["login_hint"] == "me@x.test"
    assert "agent_name_hint" not in seen  # the client has its name already
    assert form(token)["client_id"] == "client-1"

    assert [c.id for c in store.connections()] == [old.id]  # the same one, not another
    now = store.get(old.id)
    assert connection_of(events) == now and now.label == "Home plan"
    held = credential_of(old.id)
    assert (held.access, held.refresh) == ("at-1", "rt-1")
    assert held.ended is False and held.background is False  # what was asked now
    assert held.subject == "user-1"  # a sign-in that did not know its account now does


def test_signing_in_again_may_rename_it_to_its_own_label_or_a_free_one() -> None:
    old = sign_in_of("Home plan")
    assert (
        connection_of(sign(reconnect=old.id, label="home PLAN")[0]).label == "home PLAN"
    )
    assert connection_of(sign(reconnect=old.id, label="Work")[0]).label == "Work"


def test_signing_in_again_with_a_label_another_one_has_is_refused() -> None:
    old = sign_in_of("Home plan")
    sign_in_of("Work plan")
    with httpx2_respx.mock, pytest.raises(AppError) as caught:
        asyncio.run(drive(reconnect=old.id, label="work plan"))
    assert caught.value.status_code == 409 and store.get(old.id).label == "Home plan"


def test_signing_in_again_as_another_account_is_refused_and_changes_nothing() -> None:
    old = ended_of()

    async def other(info: dict) -> None:
        await come_back(info, client_id="client-2")

    failed, token = refuse(other, reconnect=old.id)
    assert (failed.status_code, failed.code) == (422, "sign_in_failed")
    assert "another account" in failed.message and not token.called
    assert store.get(old.id) == old and credential_of(old.id).ended is True


def test_signing_in_again_as_the_same_account_by_its_identity_is_fine() -> None:
    old = ended_of(subject="user-1")  # the id token of the sign-in says user-1
    events, _ = sign(reconnect=old.id)
    assert connection_of(events).id == old.id
    assert credential_of(old.id).subject == "user-1"


async def omitted(info: dict) -> None:
    """OpenAI need not repeat the client on a sign-in again: the account is only known by the id token."""
    await come_back(info, client_id=None)


def test_signing_in_again_as_another_account_by_its_identity_is_refused() -> None:
    old = ended_of(subject="someone-else")
    with httpx2_respx.mock as m:
        token = openai(m)
        revoked = m.post(oauth.REVOKE_URL).respond(200)
        with pytest.raises(AppError) as caught:
            asyncio.run(drive(omitted, reconnect=old.id))
    assert (caught.value.status_code, caught.value.code) == (422, "sign_in_failed")
    assert "another account" in caught.value.message
    assert (
        token.call_count == 1
    )  # the code was exchanged; then the account was not the one
    assert (
        form(revoked)["token"] == "rt-1"
    )  # what OpenAI issued is not kept, so it is ended
    assert store.get(old.id) == old  # and nothing was replaced


def test_another_account_is_said_even_when_ending_what_was_issued_fails() -> None:
    old = ended_of(subject="someone-else")
    with httpx2_respx.mock as m:
        openai(m)
        m.post(oauth.REVOKE_URL).respond(503)
        with pytest.raises(AppError) as caught:
            asyncio.run(drive(omitted, reconnect=old.id))
    assert "another account" in caught.value.message and store.get(old.id) == old


def test_signing_in_again_a_connection_that_is_not_there() -> None:
    with httpx2_respx.mock, pytest.raises(AppError) as caught:
        asyncio.run(drive(reconnect="0" * 32))
    assert (caught.value.status_code, caught.value.code) == (404, "not_found")
    assert "openai_host_id" not in profile_file()  # nothing was started


def test_a_key_cannot_be_signed_in_again() -> None:
    key = key_of("Work")
    with httpx2_respx.mock, pytest.raises(AppError) as caught:
        asyncio.run(drive(reconnect=key.id))
    assert (caught.value.status_code, caught.value.code) == (409, "conflict")
    assert caught.value.message == "That is a key, not a sign-in."


# ---- using the sign-in: the token for a request -----------------------------------------------------------------------
def test_a_token_that_is_good_for_a_while_is_given_with_no_call_to_openai() -> None:
    held = sign_in_of(expires_in=3600)
    with httpx2_respx.mock:  # any call would be an error: nothing is mocked
        assert asyncio.run(chatgpt.access_token(held.id)) == "old-at"


def test_a_token_that_ends_soon_is_renewed_and_the_new_pair_is_kept() -> None:
    held = sign_in_of(expires_in=config.OPENAI_REFRESH_MARGIN - 10)
    with httpx2_respx.mock as m:
        route = m.post(oauth.TOKEN_URL).respond(
            json=tokens_answer(access_token="at-2", refresh_token="rt-2")
        )
        assert asyncio.run(chatgpt.access_token(held.id)) == "at-2"
    assert form(route) == {
        "grant_type": "refresh_token",
        "client_id": "client-1",
        "refresh_token": "old-rt",
        "resource": oauth.RESOURCE,
    }
    now = credential_of(held.id)
    assert (now.access, now.refresh) == (
        "at-2",
        "rt-2",
    )  # the old refresh token is no good
    assert time.time() + 3500 < now.expires_at <= time.time() + 3600
    assert (now.client_id, now.email, now.ended) == ("client-1", "me@x.test", False)
    assert store.get(held.id).label == "Home plan"
    on_disk = json.loads(config.MODELS_FILE.read_text())[0]["credential"]
    assert on_disk["refresh"] == "rt-2"  # on disk, not only in memory


def test_callers_that_ask_at_the_same_time_renew_once() -> None:
    """A refresh token is good once: the second call with it would end the sign-in. So the callers
    that arrive while OpenAI is being asked wait for that answer, and none asks again."""
    held = sign_in_of(expires_in=10)
    asked: list[str] = []

    async def slowly(request: httpx2.Request) -> httpx2.Response:
        asked.append(form_of(request)["refresh_token"])
        await asyncio.sleep(0.05)  # a network takes time: the others come in meanwhile
        return httpx2.Response(
            200, json=tokens_answer(access_token="at-2", refresh_token="rt-2")
        )

    async def many():
        return await asyncio.gather(*(chatgpt.access_token(held.id) for _ in range(6)))

    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).mock(side_effect=slowly)
        got = asyncio.run(many())
    assert got == ["at-2"] * 6 and asked == ["old-rt"]


def test_a_caller_that_goes_away_does_not_lose_the_new_refresh_token() -> None:
    held = sign_in_of(expires_in=10)

    async def go() -> None:
        began, let_go = asyncio.Event(), asyncio.Event()

        async def slowly(_: httpx2.Request) -> httpx2.Response:
            began.set()
            await let_go.wait()  # OpenAI answers when the caller is no longer there
            return httpx2.Response(
                200, json=tokens_answer(access_token="at-2", refresh_token="rt-2")
            )

        with httpx2_respx.mock as m:
            m.post(oauth.TOKEN_URL).mock(side_effect=slowly)
            caller = asyncio.create_task(chatgpt.access_token(held.id))
            await asyncio.wait_for(began.wait(), 5)
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
            let_go.set()
            while chatgpt._renewing:
                await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(go(), 10))
    assert credential_of(held.id).refresh == "rt-2"


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"error": "invalid_grant"}, id="invalid_grant"),
        pytest.param(
            {"error": {"code": "refresh_token_expired", "message": "Too long."}},
            id="an error object",
        ),
        pytest.param({"code": "refresh_token_reused"}, id="a bare code"),
    ],
)
def test_a_sign_in_that_openai_would_not_renew_is_ended_and_its_tokens_dropped(
    answer,
) -> None:
    held = sign_in_of(expires_in=10, subject="user-1")
    with httpx2_respx.mock as m:
        route = m.post(oauth.TOKEN_URL).respond(400, json=answer)
        for _ in range(2):  # the second time there is no call: it is known
            with pytest.raises(AppError) as caught:
                asyncio.run(chatgpt.access_token(held.id))
            assert (caught.value.status_code, caught.value.code) == (
                401,
                "sign_in_ended",
            )
            assert (
                caught.value.message == "The ChatGPT sign-in has ended. Sign in again."
            )
    assert route.call_count == 1
    now = credential_of(held.id)
    assert (now.ended, now.signed_out) == (
        True,
        False,
    )  # OpenAI ended it, not the person
    assert (now.access, now.refresh, now.expires_at) == (None, None, 0)
    assert (now.client_id, now.subject, now.email) == (
        "client-1",
        "user-1",
        "me@x.test",
    )  # the account is kept: signing in again asks for the same client
    assert "old-rt" not in config.MODELS_FILE.read_text()


def test_a_sign_in_with_no_tokens_is_ended_for_whoever_asks() -> None:
    held = ended_of()
    with httpx2_respx.mock, pytest.raises(AppError) as caught:
        asyncio.run(chatgpt.access_token(held.id))
    assert caught.value.code == "sign_in_ended"


def test_an_ended_sign_in_is_said_so_even_when_its_token_is_still_good() -> None:
    held = sign_in_of(expires_in=3600, ended=True)
    with httpx2_respx.mock, pytest.raises(AppError) as caught:
        asyncio.run(chatgpt.access_token(held.id))
    assert caught.value.code == "sign_in_ended"


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"return_value": httpx2.Response(503, text="down")}, id="503"),
        pytest.param({"side_effect": httpx2.ConnectError("no route")}, id="no route"),
    ],
)
def test_openai_not_answering_leaves_the_sign_in_as_it_was(answer) -> None:
    held = sign_in_of(expires_in=10)
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).mock(**answer)
        with pytest.raises(AppError) as caught:
            asyncio.run(chatgpt.access_token(held.id))
    assert (caught.value.status_code, caught.value.code) == (502, "openai_unreachable")
    assert (
        store.get(held.id) == held
    )  # not ended, nothing replaced: the next try may do

    with httpx2_respx.mock as m:  # OpenAI is back
        m.post(oauth.TOKEN_URL).respond(
            json=tokens_answer(access_token="at-2", refresh_token="rt-2")
        )
        assert asyncio.run(chatgpt.access_token(held.id)) == "at-2"


def test_another_refusal_to_renew_is_not_the_end_of_the_sign_in() -> None:
    held = sign_in_of(expires_in=10)
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(400, json={"error": "invalid_request"})
        with pytest.raises(AppError) as caught:
            asyncio.run(chatgpt.access_token(held.id))
    assert (caught.value.status_code, caught.value.code) == (502, "sign_in_failed")
    assert store.get(held.id) == held and credential_of(held.id).ended is False


def test_a_sign_in_done_again_while_openai_was_asked_is_not_overwritten() -> None:
    held = sign_in_of(expires_in=10)
    assert isinstance(held.credential, OAuth)
    newer = held.model_copy(
        update={
            "credential": held.credential.model_copy(
                update={
                    "access": "at-new",
                    "refresh": "rt-new",
                    "expires_at": time.time() + 3600,
                }
            )
        }
    )

    def meanwhile(_: httpx2.Request) -> httpx2.Response:
        store.replace(newer)  # the person signed in again while OpenAI was asked
        return httpx2.Response(
            200, json=tokens_answer(access_token="at-2", refresh_token="rt-2")
        )

    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).mock(side_effect=meanwhile)
        assert asyncio.run(chatgpt.access_token(held.id)) == "at-new"
    now = credential_of(held.id)
    assert (now.access, now.refresh) == ("at-new", "rt-new")


def test_a_key_is_not_a_sign_in_and_an_unknown_id_is_not_there() -> None:
    key = key_of("Work")
    with pytest.raises(AppError) as caught:
        asyncio.run(chatgpt.access_token(key.id))
    assert (caught.value.status_code, caught.value.code) == (409, "conflict")
    with pytest.raises(AppError) as caught:
        asyncio.run(chatgpt.access_token("0" * 32))
    assert (caught.value.status_code, caught.value.code) == (404, "not_found")


# ---- signing out -----------------------------------------------------------------------------------------------------
def test_signing_out_asks_openai_to_end_the_sign_in() -> None:
    held = sign_in_of()
    with httpx2_respx.mock as m:
        route = m.post(oauth.REVOKE_URL).respond(200)
        assert asyncio.run(chatgpt.revoke(held)) is True  # OpenAI confirmed
    assert form(route) == {
        "token": "old-rt",
        "token_type_hint": "refresh_token",
        "client_id": "client-1",
    }


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(
            {
                "return_value": httpx2.Response(
                    400, json={"error": "invalid_client", "refresh_token": "old-rt"}
                )
            },
            id="refused",
        ),
        pytest.param({"return_value": httpx2.Response(503)}, id="503"),
        pytest.param({"side_effect": httpx2.ConnectError("no route")}, id="no route"),
    ],
)
def test_a_revocation_that_fails_is_only_logged_and_without_the_tokens(
    answer, caplog
) -> None:
    held = sign_in_of()
    with httpx2_respx.mock as m, caplog.at_level(logging.WARNING):
        m.post(oauth.REVOKE_URL).mock(**answer)
        # signing out must work with no network; the person is told it was not confirmed
        assert asyncio.run(chatgpt.revoke(held)) is False
    assert "OpenAI did not confirm that the sign-in ended" in caplog.text
    assert "old-rt" not in caplog.text and "old-at" not in caplog.text


def test_a_revocation_that_hangs_is_given_up_on(monkeypatch) -> None:
    monkeypatch.setattr(config, "OPENAI_REVOKE_TIMEOUT", 0.2)
    held = sign_in_of()

    async def hangs(_: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        return httpx2.Response(200)

    began = time.monotonic()
    with httpx2_respx.mock as m:
        m.post(oauth.REVOKE_URL).mock(side_effect=hangs)
        assert asyncio.run(chatgpt.revoke(held)) is False
    assert time.monotonic() - began < 5


def test_a_sign_in_with_no_tokens_has_nothing_to_end_at_openai() -> None:
    with httpx2_respx.mock:  # a call would be an error: nothing is mocked
        assert asyncio.run(chatgpt.revoke(ended_of())) is True


def test_a_key_has_nothing_to_revoke() -> None:
    key = key_of("Work")
    with pytest.raises(AppError) as caught:
        asyncio.run(chatgpt.revoke(key))
    assert caught.value.code == "conflict"


def test_signing_out_ends_the_sign_in_at_openai_and_keeps_the_account() -> None:
    held = sign_in_of(subject="user-1")
    with httpx2_respx.mock as m:
        route = m.post(oauth.REVOKE_URL).respond(200)
        out, confirmed = asyncio.run(chatgpt.sign_out(held.id))
    assert confirmed is True
    assert form(route) == {
        "token": "old-rt",
        "token_type_hint": "refresh_token",
        "client_id": "client-1",
    }
    kept = credential_of(held.id)
    assert out == store.get(held.id) and (out.id, out.label) == (held.id, "Home plan")
    assert (kept.access, kept.refresh, kept.expires_at) == (None, None, 0)  # no tokens
    assert (kept.ended, kept.signed_out) == (True, True)  # and the person did it
    assert (kept.client_id, kept.subject, kept.email) == (
        "client-1",
        "user-1",
        "me@x.test",
    )  # the account is kept
    assert "old-at" not in config.MODELS_FILE.read_text()
    assert "old-rt" not in config.MODELS_FILE.read_text()
    with pytest.raises(AppError) as caught:
        asyncio.run(chatgpt.access_token(held.id))
    assert caught.value.code == "sign_in_ended"


def test_signing_out_with_no_way_to_reach_openai_signs_out_and_says_so(caplog) -> None:
    held = sign_in_of()
    with httpx2_respx.mock as m, caplog.at_level(logging.WARNING):
        m.post(oauth.REVOKE_URL).mock(side_effect=httpx2.ConnectError("no route"))
        _, confirmed = asyncio.run(chatgpt.sign_out(held.id))
    assert confirmed is False
    assert credential_of(held.id).signed_out and credential_of(held.id).access is None
    assert "old-rt" not in caplog.text


def test_signing_out_waits_for_a_renewal_and_ends_the_newest_token() -> None:
    held = sign_in_of(expires_in=10)

    async def go() -> dict[str, str]:
        began, let_go = asyncio.Event(), asyncio.Event()

        async def slowly(_: httpx2.Request) -> httpx2.Response:
            began.set()
            await let_go.wait()
            return httpx2.Response(
                200, json=tokens_answer(access_token="at-2", refresh_token="rt-2")
            )

        with httpx2_respx.mock as m:
            m.post(oauth.TOKEN_URL).mock(side_effect=slowly)
            revoked = m.post(oauth.REVOKE_URL).respond(200)
            renewal = asyncio.create_task(chatgpt.access_token(held.id))
            await asyncio.wait_for(began.wait(), 5)
            leaving = asyncio.create_task(chatgpt.sign_out(held.id))
            await asyncio.sleep(0.05)
            assert (
                not revoked.called
            )  # it waits for the renewal: the old token is not the one to end
            let_go.set()
            await asyncio.wait_for(asyncio.gather(renewal, leaving), 10)
            return form(revoked)

    assert asyncio.run(go())["token"] == "rt-2"
    assert credential_of(held.id).signed_out is True


def test_signing_out_twice_is_fine_and_asks_nothing_the_second_time() -> None:
    held = sign_in_of()
    with httpx2_respx.mock as m:
        m.post(oauth.REVOKE_URL).respond(200)
        asyncio.run(chatgpt.sign_out(held.id))
    with httpx2_respx.mock:  # nothing is left to end: a call would be an error
        _, confirmed = asyncio.run(chatgpt.sign_out(held.id))
    assert confirmed is True and credential_of(held.id).signed_out is True


def test_signing_out_a_key_or_one_that_is_not_there() -> None:
    key = key_of("Work")
    for connection_id, status, code in (
        (key.id, 409, "conflict"),
        ("0" * 32, 404, "not_found"),
    ):
        with pytest.raises(AppError) as caught:
            asyncio.run(chatgpt.sign_out(connection_id))
        assert (caught.value.status_code, caught.value.code) == (status, code)


def test_after_signing_out_signing_in_again_asks_for_the_same_client() -> None:
    """The point of keeping the account: no second registration, so no second Protean in ChatGPT's
    list of connected apps."""
    held = sign_in_of(subject="user-1")
    with httpx2_respx.mock as m:
        m.post(oauth.REVOKE_URL).respond(200)
        asyncio.run(chatgpt.sign_out(held.id))
    seen: dict[str, str] = {}

    async def person(info: dict) -> None:
        seen.update(query(info["authorizationUrl"]))
        await come_back(info)

    _, token = sign(person, reconnect=held.id)
    assert seen["client_id"] == "client-1" and "agent_name_hint" not in seen
    assert seen["login_hint"] == "me@x.test"
    assert form(token)["client_id"] == "client-1"
    assert [c.id for c in store.connections()] == [held.id]  # the same one
    now = credential_of(held.id)
    assert (now.access, now.refresh) == ("at-1", "rt-1")
    assert (now.ended, now.signed_out, now.subject) == (False, False, "user-1")
