"""Signing in with ChatGPT: the calls to OpenAI's sign-in server (mocked) and the id token check."""

import base64
import hashlib
import json
import logging
import time

import httpx2
import httpx2_respx
import jwt
import pytest
from chatgpt_fake import (
    HOST,
    OTHER_KEY,
    form,
    id_token,
    jwk,
    query,
    tokens_answer,
)
from helpers import run

from protean import config
from protean.providers import openai_oauth as oauth


# ---- the address of the sign-in page ------------------------------------------------------------
def test_the_first_sign_in_of_an_account_asks_openai_for_a_client() -> None:
    url = oauth.authorize_url(
        client_id=None,
        host_id=HOST,
        redirect_uri="http://127.0.0.1:5555/auth/callback",
        state="s-1",
        nonce="n-1",
        challenge="c-1",
    )
    assert url.startswith("https://auth.openai.com/api/accounts/authorize?")
    assert query(url) == {
        "client_id": "dynamic_agent_client",
        "agent_name_hint": "Protean",
        "ext_agent_host_id": f"urn:uuid:{HOST}",
        "response_type": "code",
        "redirect_uri": "http://127.0.0.1:5555/auth/callback",
        "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
        "resource": "https://api.openai.com/v1",
        "state": "s-1",
        "nonce": "n-1",
        "code_challenge_method": "S256",
        "code_challenge": "c-1",
    }


def test_signing_in_again_uses_the_account_s_client_and_names_the_account() -> None:
    url = oauth.authorize_url(
        client_id="client-1",
        host_id=HOST,
        redirect_uri="http://127.0.0.1:5555/auth/callback",
        state="s",
        nonce="n",
        challenge="c",
        login_hint="me@x.test",
    )
    q = query(url)
    assert q["client_id"] == "client-1" and q["login_hint"] == "me@x.test"
    assert "agent_name_hint" not in q  # the client already has a name


def test_the_app_is_called_what_config_says() -> None:
    assert config.CHATGPT_APP_NAME == "Protean"


def test_pkce_is_s256_and_every_value_is_new() -> None:
    a, b = oauth.pkce(), oauth.pkce()
    digest = hashlib.sha256(a.verifier.encode()).digest()
    assert a.challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert len(a.verifier) >= 43 and a.verifier != b.verifier
    assert oauth.random_value() != oauth.random_value()


# ---- the code for the tokens ---------------------------------------------------------------------
def test_the_code_is_exchanged_for_the_tokens() -> None:
    before = time.time()
    with httpx2_respx.mock as m:
        route = m.post(oauth.TOKEN_URL).respond(json=tokens_answer())
        got = run(
            oauth.exchange(
                "code-1", "client-1", "http://127.0.0.1:5/auth/callback", "verifier-1"
            )
        )
    assert form(route) == {
        "grant_type": "authorization_code",
        "client_id": "client-1",
        "code": "code-1",
        "code_verifier": "verifier-1",
        "redirect_uri": "http://127.0.0.1:5/auth/callback",
        "resource": "https://api.openai.com/v1",
    }
    assert route.calls.last.request.headers["user-agent"].startswith("Protean/")
    assert (got.access, got.refresh, got.id_token) == ("at-1", "rt-1", "x.y.z")
    assert before + 3600 <= got.expires_at <= time.time() + 3600


def test_a_missing_lifetime_is_an_hour() -> None:
    answer = {k: v for k, v in tokens_answer().items() if k != "expires_in"}
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(json=answer)
        got = run(
            oauth.exchange("c", "client-1", "http://127.0.0.1:5/auth/callback", "v")
        )
    assert 3500 <= got.expires_at - time.time() <= 3600


def test_without_token_sharing_there_is_no_sign_in() -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(
            json=tokens_answer(scope="openid profile email")
        )
        with pytest.raises(
            oauth.SignInRefused,
            match="without allowing Protean to use your ChatGPT plan",
        ):
            run(
                oauth.exchange("c", "client-1", "http://127.0.0.1:5/auth/callback", "v")
            )


@pytest.mark.parametrize(
    ("status", "body", "said"),
    [
        (
            400,
            {"error": "invalid_request", "error_description": "Code expired."},
            "Code expired. (invalid_request)",
        ),
        (401, {"error": "invalid_client"}, "invalid_client"),
        (200, {"error": "access_denied"}, "access_denied"),
        (403, {"detail": "no"}, "HTTP 403"),
        (302, None, "HTTP 302"),
    ],
)
def test_what_openai_refuses_is_said_in_its_words_and_nothing_else(
    status, body, said
) -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(
            status, json={**(body or {}), "refresh_token": "LEAKED"} if body else None
        )
        with pytest.raises(oauth.SignInRefused) as caught:
            run(
                oauth.exchange("c", "client-1", "http://127.0.0.1:5/auth/callback", "v")
            )
    assert said in str(caught.value) and "LEAKED" not in str(caught.value)


def test_a_code_openai_will_not_honour_comes_with_a_word_about_the_plan() -> None:
    """`invalid_grant` is all OpenAI says, whether the code went stale or the account has no plan that
    allows plan usage: the person is told both, and what to do."""
    for body in (
        {"error": "invalid_grant"},
        {"error": "invalid_grant", "error_description": "The code is not valid."},
        {"error": {"code": "invalid_grant"}},
    ):
        with httpx2_respx.mock as m:
            m.post(oauth.TOKEN_URL).respond(400, json=body)
            with pytest.raises(oauth.SignInRefused) as caught:
                run(
                    oauth.exchange(
                        "c", "client-1", "http://127.0.0.1:5/auth/callback", "v"
                    )
                )
        message = str(caught.value)
        assert message.startswith("OpenAI would not sign you in: ")
        assert message.endswith(oauth.PLAN_HINT) and "API key" in message


def test_the_hint_is_only_for_invalid_grant() -> None:
    for body in (
        {"error": "invalid_request", "error_description": "Bad."},
        {"error": "invalid_client"},
        {"error": "access_denied"},
        {"detail": "no"},
    ):
        with httpx2_respx.mock as m:
            m.post(oauth.TOKEN_URL).respond(400, json=body)
            with pytest.raises(oauth.SignInRefused) as caught:
                run(
                    oauth.exchange(
                        "c", "client-1", "http://127.0.0.1:5/auth/callback", "v"
                    )
                )
        assert oauth.PLAN_HINT not in str(caught.value)


def test_a_long_word_of_openai_s_is_cut() -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(
            400, json={"error": "invalid_request", "error_description": "x" * 1000}
        )
        with pytest.raises(oauth.SignInRefused) as caught:
            run(
                oauth.exchange("c", "client-1", "http://127.0.0.1:5/auth/callback", "v")
            )
    assert len(str(caught.value)) < 400


def test_what_openai_answered_is_logged_without_what_was_sent(caplog) -> None:
    """For whoever has to find out why a sign-in was refused: the path, the status, the error and its
    words. Not the code, the verifier or any token."""
    with httpx2_respx.mock as m, caplog.at_level(logging.WARNING):
        m.post(oauth.TOKEN_URL).respond(
            400,
            json={
                "error": "invalid_grant",
                "error_description": "That code is no good.",
                "refresh_token": "LEAKED-REFRESH",
                "access_token": "LEAKED-ACCESS",
            },
        )
        with pytest.raises(oauth.SignInRefused):
            run(
                oauth.exchange(
                    "code-SECRET",
                    "client-1",
                    "http://127.0.0.1:5/auth/callback",
                    "verifier-SECRET",
                )
            )
    assert "/api/accounts/oauth/token" in caplog.text and "HTTP 400" in caplog.text
    assert "invalid_grant" in caplog.text and "That code is no good." in caplog.text
    for secret in ("code-SECRET", "verifier-SECRET", "LEAKED-REFRESH", "LEAKED-ACCESS"):
        assert secret not in caplog.text


def test_an_answer_that_went_well_is_not_logged(caplog) -> None:
    with httpx2_respx.mock as m, caplog.at_level(logging.WARNING):
        m.post(oauth.TOKEN_URL).respond(json=tokens_answer())
        run(oauth.exchange("c", "client-1", "http://127.0.0.1:5/auth/callback", "v"))
    assert caplog.text == ""


def test_an_answer_without_the_tokens_is_refused() -> None:
    for answer in (
        {"access_token": "a"},
        {"refresh_token": "r"},
        {},
        {"access_token": "", "refresh_token": "r"},
    ):
        with httpx2_respx.mock as m:
            m.post(oauth.TOKEN_URL).respond(json=answer)
            with pytest.raises(oauth.SignInRefused):
                run(
                    oauth.exchange(
                        "c", "client-1", "http://127.0.0.1:5/auth/callback", "v"
                    )
                )


def test_a_server_that_is_down_is_not_a_refusal() -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(503, text="down")
        with pytest.raises(oauth.OpenAIUnavailable):
            run(
                oauth.exchange("c", "client-1", "http://127.0.0.1:5/auth/callback", "v")
            )
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).mock(side_effect=httpx2.ConnectError("no route"))
        with pytest.raises(oauth.OpenAIUnavailable):
            run(
                oauth.exchange("c", "client-1", "http://127.0.0.1:5/auth/callback", "v")
            )


# ---- renewing ---------------------------------------------------------------------------------------
def test_a_renewal_sends_the_refresh_token_and_gets_a_new_pair() -> None:
    with httpx2_respx.mock as m:
        route = m.post(oauth.TOKEN_URL).respond(
            json=tokens_answer(access_token="at-2", refresh_token="rt-2")
        )
        got = run(oauth.refresh("client-1", "rt-1"))
    assert form(route) == {
        "grant_type": "refresh_token",
        "client_id": "client-1",
        "refresh_token": "rt-1",
        "resource": "https://api.openai.com/v1",
    }
    assert (got.access, got.refresh) == ("at-2", "rt-2")


def test_a_renewal_that_sends_no_new_refresh_token_keeps_the_old_one() -> None:
    answer = {
        k: v
        for k, v in tokens_answer(access_token="at-2").items()
        if k != "refresh_token"
    }
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(json=answer)
        assert run(oauth.refresh("client-1", "rt-1")).refresh == "rt-1"


def test_a_refresh_token_that_is_refused_ends_the_sign_in() -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(400, json={"error": "invalid_grant"})
        with pytest.raises(oauth.SignInEnded):
            run(oauth.refresh("client-1", "rt-1"))


SIX = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}
# the docs name the codes, not the shape of the answer: OAuth's own, an error object, a bare code
SHAPES = {
    "oauth": lambda code: {"error": code, "error_description": "It is no good."},
    "nested": lambda code: {"error": {"code": code, "message": "It is no good."}},
    "bare": lambda code: {"code": code},
}


def test_the_codes_that_end_a_sign_in_are_the_six_the_docs_name() -> None:
    assert oauth.ENDED_BY == SIX  # a change here is a decision, not a slip


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("code", sorted(SIX))
def test_a_refresh_refused_with_a_code_of_the_docs_ends_the_sign_in(
    code, shape
) -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(400, json=SHAPES[shape](code))
        with pytest.raises(oauth.SignInEnded):
            run(oauth.refresh("client-1", "rt-1"))


def test_a_code_that_is_not_one_of_them_is_not_the_end() -> None:
    for body in (
        {
            "error": "invalid_client"
        },  # a mistake of this app's, not the end of a sign-in
        {"error": "something_new"},
        {"error": {"code": "invalid_client"}},
        {"detail": "no"},
    ):
        with httpx2_respx.mock as m:
            m.post(oauth.TOKEN_URL).respond(401, json=body)
            with pytest.raises(oauth.SignInRefused):
                run(oauth.refresh("client-1", "rt-1"))


def test_a_server_error_is_not_the_end_even_when_it_names_a_code() -> None:
    """Credentials are not dropped for a failure of OpenAI's infrastructure."""
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(503, json={"error": "refresh_token_expired"})
        with pytest.raises(oauth.OpenAIUnavailable):
            run(oauth.refresh("client-1", "rt-1"))


def test_another_failure_to_renew_is_not_the_end_of_the_sign_in() -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(400, json={"error": "invalid_request"})
        with pytest.raises(oauth.SignInRefused):
            run(oauth.refresh("client-1", "rt-1"))
    with httpx2_respx.mock as m:
        m.post(oauth.TOKEN_URL).respond(502)
        with pytest.raises(oauth.OpenAIUnavailable):
            run(oauth.refresh("client-1", "rt-1"))


# ---- signing out ---------------------------------------------------------------------------------------
def test_signing_out_asks_openai_to_end_the_sign_in() -> None:
    with httpx2_respx.mock as m:
        route = m.post(oauth.REVOKE_URL).respond(200)
        run(oauth.revoke("client-1", "rt-1"))
    assert form(route) == {
        "token": "rt-1",
        "token_type_hint": "refresh_token",
        "client_id": "client-1",
    }


def test_a_revocation_that_fails_says_so() -> None:
    with httpx2_respx.mock as m:
        m.post(oauth.REVOKE_URL).respond(400, json={"error": "invalid_client"})
        with pytest.raises(oauth.SignInRefused):
            run(oauth.revoke("client-1", "rt-1"))
    with httpx2_respx.mock as m:
        m.post(oauth.REVOKE_URL).mock(side_effect=httpx2.ReadTimeout("slow"))
        with pytest.raises(oauth.OpenAIUnavailable):
            run(oauth.revoke("client-1", "rt-1"))


# ---- the id token --------------------------------------------------------------------------------------
def verified(
    token: str, *, keys=None, client: str = "client-1", nonce: str = "nonce-1"
) -> str | None:
    with httpx2_respx.mock as m:
        m.get(oauth.JWKS_URL).respond(
            json={"keys": keys if keys is not None else [jwk()]}
        )
        return run(oauth.verify_id_token(token, client, nonce))


def test_a_good_id_token_gives_the_account() -> None:
    assert verified(id_token()) == oauth.Identity(subject="user-1", email="me@x.test")
    assert verified(id_token(email=None)) == oauth.Identity(
        subject="user-1", email=None
    )
    assert verified(id_token(email="")).email is None  # an empty one is none


def test_a_key_without_a_name_is_taken_when_it_is_the_only_one() -> None:
    got = verified(id_token(kid=None), keys=[jwk(kid=None)])
    assert got == oauth.Identity(subject="user-1", email="me@x.test")


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(lambda: id_token(nonce="another"), id="another attempt's nonce"),
        pytest.param(lambda: id_token(nonce=None), id="no nonce"),
        pytest.param(lambda: id_token(aud="another-client"), id="another client"),
        pytest.param(lambda: id_token(iss="https://evil.example"), id="another issuer"),
        pytest.param(lambda: id_token(exp=int(time.time()) - 3600), id="ended"),
        pytest.param(lambda: id_token(sub=None), id="no subject"),
        pytest.param(lambda: id_token(sub=" "), id="an empty subject"),
        pytest.param(lambda: id_token(key=OTHER_KEY), id="signed by someone else"),
        pytest.param(lambda: id_token(kid="unknown"), id="a key OpenAI does not have"),
        pytest.param(lambda: "not.a.token", id="not a token"),
        pytest.param(
            lambda: jwt.encode({"sub": "u"}, "s" * 32, algorithm="HS256"),
            id="a shared-secret token",
        ),
    ],
)
def test_an_id_token_that_is_not_for_this_sign_in_is_refused(bad) -> None:
    with pytest.raises(oauth.SignInRefused, match="could not verify"):
        verified(bad())


def test_an_unsigned_token_is_refused() -> None:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    body = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "iss": oauth.ISSUER,
                    "aud": "client-1",
                    "sub": "u",
                    "nonce": "nonce-1",
                    "exp": int(time.time()) + 600,
                }
            ).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    with pytest.raises(oauth.SignInRefused):
        verified(f"{header}.{body}.")


def test_a_key_list_that_cannot_be_had_is_not_a_refusal() -> None:
    for respond in (
        lambda r: r.respond(500),
        lambda r: r.respond(200, text="not json"),
    ):
        with httpx2_respx.mock as m:
            respond(m.get(oauth.JWKS_URL))
            with pytest.raises(oauth.OpenAIUnavailable):
                run(oauth.verify_id_token(id_token(), "client-1", "nonce-1"))
