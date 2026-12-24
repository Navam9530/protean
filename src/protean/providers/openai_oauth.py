"""Signing in with ChatGPT: the calls to OpenAI's sign-in server, and what it sends back.

This is the flow OpenAI offers apps for using a person's ChatGPT plan, under its "Sign in with
ChatGPT" terms (the app signs in under its own name, keeps the tokens on the person's machine, and
asks before it uses the plan in the background). OpenAI documents it for open-source and locally
hosted apps (https://developers.openai.com/siwc, the `token-sharing-open-source` pages) and lists its
endpoints in https://auth.openai.com/.well-known/openid-configuration. Pi and OpenCode make the same
calls. Everything that could change is here, in one place.

The steps of a sign-in (the docstrings and comments here and in `providers/chatgpt.py` say "Step N" for
these numbers; the UI is Protean's page, the browser is the tab where the person signs in):

    UI                        Backend                   auth.openai.com           Browser
    |                         |                         |                         |
 1  |-- sign-in stream ------>|                         |                         |
 2  |                         |- listen on 127.0.0.1, any free port (the browser returns there, 7)
    |                         |- PKCE, state, nonce, the authorization address
 3  |<-- url event -----------|                         |                         |
 4  |-- click "Open the sign-in page" ------------------------------------------->|
 5  |                         |                         |<-- GET /authorize ------|
    |                         |                         |  sign in if needed, pick the account, Allow
 6  |                         |                         |-- redirect ------------>|
 7  |                         |<-- GET :PORT/auth/callback?code,state,client_id --|
    |                         |- check the state (a callback with another one is ignored)
 8  |                         |-- POST code, verifier ->|                         |
    |                         |<-- tokens --------------|                         |
    |                         |- access, refresh, id token; the scope must include token sharing
 9  |                         |-- GET keys ------------>|                         |
    |                         |<-- signing keys --------|                         |
    |                         |- check the id token: signature, issuer, audience, expiry, nonce
10  |                         |- keep the connection: a new one, or the one signed in again
11  |<-- done event ----------|                         |                         |
    |- put the connection in the list, say who signed in

later, no browser:
R1  |                         |-- POST refresh token -->|                         |
    |                         |<-- new token pair ------|                         |
    |                         | before a call, if the access token ends within 5 minutes; the old
    |                         | refresh token is good once: the new pair is kept before it is used
    |                         | or `invalid_grant` or five other codes (`ENDED_BY`): the sign-in is over
R2  |                         |-- POST revoke --------->|                         |
    |                         | Sign out, or Delete: a try of 5 s; the tokens are dropped either way

There is no app registered with OpenAI. In step 2 the first sign-in of an account asks for a client
in the placeholder `dynamic_agent_client` and says what the app is called; OpenAI answers in step 6
with the client it made for that ChatGPT account (the callback's `client_id`), which every later call
needs. A client takes only its own account, so signing in again asks for that client and names the
account (`login_hint`). The address also says which installation this is (`ext_agent_host_id`).

When the browser cannot reach this machine (Protean runs on another one), the person pastes the
address it ended at, and the UI sends it: that does step 7 by hand (`chatgpt.paste`).

R1 renews the access token with the refresh token (it is used once, and a new one comes back). R2 asks
OpenAI to end the sign-in when it is signed out (the account's client is kept, so that signing in again
makes no new one) or deleted (all of it is forgotten). Nothing here reads or writes a file.

Two things differ from the docs on purpose. A sign-in that was not allowed to use the plan (no
`chatgpt.tokens.use.direct` in the scope) is refused, not kept: Protean has no use for a sign-in that is
only an identity. And the account is picked again with `login_hint`, not `id_token_hint`, so that no id
token is kept.
"""

import base64
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import httpx2
import jwt

from protean import config

log = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
REVOKE_URL = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"  # where the access token is used
REGISTRATION_CLIENT_ID = (
    "dynamic_agent_client"  # asks OpenAI to make a client for this account
)
SHARING_SCOPE = "chatgpt.tokens.use.direct"  # the plan may be used by the app: without it, no sign-in
SCOPE = f"openid profile email offline_access resource.invoke {SHARING_SCOPE}"
DEFAULT_LIFETIME = (
    3600  # seconds, when OpenAI does not say how long an access token lasts
)
CLOCK_SKEW = 60  # seconds an id token's times may be off by
# OpenAI answers a code it will not honour with `invalid_grant`, whatever the reason: a code that was used
# or has gone stale, or an account that has no plan allowed to use this (its docs say one is needed).
PLAN_HINT = (
    "If this ChatGPT account has no paid plan that allows plan usage (OpenAI's docs say one is needed), "
    "OpenAI can refuse it here: use an OpenAI API key instead. Otherwise sign in again."
)
# What OpenAI answers a refresh with when the refresh token can no longer be used: the sign-in is over.
# (`invalid_client` is not one: that is a mistake of this app's own, not the end of a sign-in.)
ENDED_BY = frozenset(
    {
        "invalid_grant",
        "invalid_refresh_token",
        "token_expired",
        "refresh_token_expired",
        "refresh_token_invalidated",
        "refresh_token_reused",
    }
)


class OpenAIUnavailable(Exception):
    """OpenAI's sign-in server could not be reached, or answered with a server error."""


class SignInEnded(Exception):
    """OpenAI would not renew the sign-in (the refresh token was refused): it has to be done again."""


class SignInRefused(Exception):
    """OpenAI, or what it sent, was not accepted. The message is for the person: it names the
    problem, never a token."""


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str


@dataclass(frozen=True)
class Identity:
    subject: (
        str  # the id token's `sub`: with the client id, what says which account it is
    )
    email: (
        str | None
    )  # to show and to pick the account again: two accounts can have the same


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str
    expires_at: float  # when `access` ends, in seconds since 1970
    scope: str
    id_token: str | None


def random_value() -> str:
    """A state or a nonce: not guessable, and used once."""
    return secrets.token_urlsafe(32)


def pkce() -> Pkce:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return Pkce(verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"))


def authorize_url(
    *,
    client_id: str | None,
    host_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    challenge: str,
    login_hint: str | None = None,
) -> str:
    """Step 2: the authorization address the person is sent to (step 3 tells the UI). `client_id`
    None: the first sign-in of an account, which asks OpenAI to make the client and says what the
    app is called. Else the client OpenAI made for the account being signed in again, and
    `login_hint` (its email) picks the account on OpenAI's page."""
    params = {
        "client_id": client_id or REGISTRATION_CLIENT_ID,
        **({} if client_id else {"agent_name_hint": config.CHATGPT_APP_NAME}),
        "ext_agent_host_id": f"urn:uuid:{host_id}",
        **({"login_hint": login_hint} if login_hint else {}),
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "resource": RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def _client() -> httpx2.AsyncClient:
    """One client for each call: they are rare, and a call that sends a token must not follow a redirect."""
    return httpx2.AsyncClient(
        timeout=config.OPENAI_TIMEOUT,
        follow_redirects=False,
        headers={
            "User-Agent": f"{config.CHATGPT_APP_NAME}/{config.VERSION}",
            "Accept": "application/json",
        },
    )


def _said(body: object, status: int) -> str:
    """What OpenAI said was wrong, in its words and then its code; never the rest of the answer."""
    if isinstance(body, dict):
        error = body.get("error")
        description = body.get("error_description")
        if isinstance(error, str) and isinstance(description, str) and description:
            return f"{description} ({error})"[:300]
        if isinstance(error, str):
            return error[:300]
    return f"HTTP {status}"


def _code(body: object) -> str | None:
    """The machine-readable code of an error answer: `error` when it is a string (as OAuth says), else
    `error.code`, else `code`. The docs name the codes but not the shape of the answer."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, str):
            return error
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            return error["code"]
        if isinstance(body.get("code"), str):
            return body["code"]
    return None


async def _post(url: str, form: dict[str, str]) -> tuple[int, object]:
    try:
        async with _client() as client:
            answer = await client.post(url, data=form)
    except httpx2.HTTPError as exc:
        raise OpenAIUnavailable(type(exc).__name__) from exc
    if answer.status_code >= 500:
        raise OpenAIUnavailable(f"HTTP {answer.status_code}")
    try:
        body = answer.json()
    except ValueError:
        body = None
    if answer.status_code >= 400 or (isinstance(body, dict) and "error" in body):
        # What OpenAI said, for whoever has to find out why: an error code and its words. No token is in
        # them, and nothing that was sent is logged.
        log.warning(
            "OpenAI answered %s with HTTP %s: %s",
            urlsplit(url).path,
            answer.status_code,
            _said(body, answer.status_code),
        )
    return answer.status_code, body


def _tokens(body: object, status: int, old_refresh: str | None = None) -> Tokens:
    if not isinstance(body, dict):
        raise SignInRefused(
            f"OpenAI answered in a way Protean cannot read ({_said(body, status)})."
        )
    access = body.get("access_token")
    refresh = body.get("refresh_token") or old_refresh
    if (
        not isinstance(access, str)
        or not access
        or not isinstance(refresh, str)
        or not refresh
    ):
        raise SignInRefused("OpenAI did not send the tokens of a sign-in.")
    lifetime = body.get("expires_in")
    if (
        not isinstance(lifetime, (int, float))
        or isinstance(lifetime, bool)
        or lifetime <= 0
    ):
        lifetime = DEFAULT_LIFETIME
    id_token = body.get("id_token")
    scope = body.get("scope")
    return Tokens(
        access=access,
        refresh=refresh,
        expires_at=time.time() + lifetime,
        scope=scope if isinstance(scope, str) else "",
        id_token=id_token if isinstance(id_token, str) and id_token else None,
    )


async def exchange(
    code: str, client_id: str, redirect_uri: str, verifier: str
) -> Tokens:
    """Step 8: the code the browser brought, for the tokens. Refused unless token sharing was granted."""
    status, body = await _post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "resource": RESOURCE,
        },
    )
    if status >= 400 or (isinstance(body, dict) and "error" in body):
        said = f"OpenAI would not sign you in: {_said(body, status)}."
        raise SignInRefused(
            f"{said} {PLAN_HINT}" if _code(body) == "invalid_grant" else said
        )
    tokens = _tokens(body, status)
    if SHARING_SCOPE not in tokens.scope.split():
        raise SignInRefused(
            "The sign-in finished without allowing Protean to use your ChatGPT plan. Sign in again and "
            "allow it, or use an OpenAI API key."
        )
    return tokens


async def refresh(client_id: str, refresh_token: str) -> Tokens:
    """R1: a new access token. OpenAI answers with a new refresh token too, and the old one is no longer
    good: the caller keeps the new pair before it uses anything. Raises `SignInEnded` when OpenAI
    would not renew (the person signed out elsewhere, or it has been too long): any of `ENDED_BY`."""
    status, body = await _post(
        TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
            "resource": RESOURCE,
        },
    )
    if _code(body) in ENDED_BY:
        raise SignInEnded
    if status >= 400 or (isinstance(body, dict) and "error" in body):
        raise SignInRefused(
            f"OpenAI would not renew the sign-in: {_said(body, status)}."
        )
    return _tokens(body, status, old_refresh=refresh_token)


async def revoke(client_id: str, refresh_token: str) -> None:
    """R2: ask OpenAI to end the sign-in. A token that is already ended is answered the same way."""
    status, body = await _post(
        REVOKE_URL,
        {
            "token": refresh_token,
            "token_type_hint": "refresh_token",
            "client_id": client_id,
        },
    )
    if status >= 400:
        raise SignInRefused(f"OpenAI would not end the sign-in: {_said(body, status)}.")


async def verify_id_token(id_token: str, client_id: str, nonce: str) -> Identity:
    """Step 9: the id token is OpenAI's word for who signed in, for this client and this attempt. Returns
    the account: its `sub` (with the client id, that is what says which account it is) and its email."""
    bad = SignInRefused(
        "The sign-in returned an id token that Protean could not verify."
    )
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError:
        raise bad from None
    if header.get("alg") != "RS256":  # never what the token itself asks for
        raise bad
    try:
        async with _client() as client:
            keys = (await client.get(JWKS_URL)).json().get("keys", [])
    except (httpx2.HTTPError, ValueError, AttributeError) as exc:
        raise OpenAIUnavailable(type(exc).__name__) from exc
    kid = header.get("kid")
    found = [k for k in keys if isinstance(k, dict) and k.get("kid") == kid]
    if not found and kid is None and len(keys) == 1:
        found = keys
    if not found:
        raise bad
    try:
        claims = jwt.decode(
            id_token,
            jwt.PyJWK(found[0]).key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ISSUER,
            leeway=CLOCK_SKEW,
            options={"require": ["exp", "nonce", "sub"]},
        )
    except jwt.PyJWTError, ValueError:
        raise bad from None
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise bad
    if not isinstance(claims.get("sub"), str) or not claims["sub"].strip():
        raise bad
    email = claims.get("email")
    return Identity(
        subject=claims["sub"], email=email if isinstance(email, str) and email else None
    )
