"""What the tests of signing in with ChatGPT share: the id token OpenAI would send (signed with a key made
here), OpenAI's sign-in server answering on a mocked router, and the person's browser coming back to the
address Protean listens on."""

import asyncio
import json
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from protean.providers import openai_oauth as oauth

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
HOST = "0b8d0c1e-6a53-4d6a-9d5e-2f6f3f7a1c11"


def jwk(key=KEY, kid: str | None = "k1") -> dict:
    data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {**data, **({"kid": kid} if kid else {}), "use": "sig", "alg": "RS256"}


def id_token(
    client: str = "client-1",
    nonce: str = "nonce-1",
    key=KEY,
    kid: str | None = "k1",
    **claims,
) -> str:
    now = int(time.time())
    payload = {
        "iss": oauth.ISSUER,
        "aud": client,
        "sub": "user-1",
        "nonce": nonce,
        "iat": now,
        "exp": now + 600,
        "email": "me@x.test",
        **claims,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(
        payload, key, algorithm="RS256", headers={"kid": kid} if kid else {}
    )


def tokens_answer(**more) -> dict:
    return {
        "access_token": "at-1",
        "refresh_token": "rt-1",
        "id_token": "x.y.z",
        "expires_in": 3600,
        "scope": f"openid profile email offline_access resource.invoke {oauth.SHARING_SCOPE}",
        **more,
    }


def form_of(request: httpx2.Request) -> dict[str, str]:
    """What a request sent, as a form."""
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def form(route) -> dict[str, str]:
    """What the last request to a mocked route sent, as a form."""
    return form_of(route.calls.last.request)


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


# ---- OpenAI's sign-in server ---------------------------------------------------------------------------------
def openai(
    m,
    *,
    email: str | None = "me@x.test",
    token=None,
    jwks=None,
    id_claims=None,
    **answer,
):
    """Make OpenAI's sign-in server answer on the respx router `m`: its keys, and a token endpoint that
    answers the code of a sign-in (see `address`: the code carries the attempt's nonce) with tokens and
    an id token made for that attempt. What is on this machine (the listener, the app) is left to
    the real thing. `token`, `jwks`: the one answer to give instead; `id_claims`: changes to the id
    token; `answer`: changes to the tokens' fields (None leaves one out). Returns the token
    endpoint's route."""
    m.route(host="127.0.0.1").pass_through()
    m.get(oauth.JWKS_URL).mock(
        return_value=jwks or httpx2.Response(200, json={"keys": [jwk()]})
    )

    def issue(request: httpx2.Request) -> httpx2.Response:
        sent = form_of(request)
        nonce = sent.get("code", "").removeprefix("code-for-")
        made = id_token(
            **{
                "client": sent.get("client_id", ""),
                "nonce": nonce,
                "email": email,
                **(id_claims or {}),
            }
        )
        fields = tokens_answer(**{"id_token": made, **answer})
        return httpx2.Response(
            200, json={k: v for k, v in fields.items() if v is not None}
        )

    if token is not None:
        return m.post(oauth.TOKEN_URL).mock(return_value=token)
    return m.post(oauth.TOKEN_URL).mock(side_effect=issue)


# ---- the person's browser -----------------------------------------------------------------------------------
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({})
)  # this machine is not behind a proxy


def status_of(url: str) -> int:
    """Open an address on this machine and say what status it answered."""
    try:
        with _opener.open(url, timeout=10) as answered:
            return answered.status
    except urllib.error.HTTPError as refused:
        return refused.code


def address(info: dict, **params: str | None) -> str:
    """Where the browser comes back to, as the sign-in page sends it: this attempt's state, a code for
    it (the code carries the nonce, which is how the mocked token endpoint knows the attempt), and
    the client OpenAI made. `params` replace those (None leaves one out). This is also what a person
    pastes when their browser could not reach Protean."""
    asked = query(info["authorizationUrl"])
    given = {
        "state": asked["state"],
        "code": f"code-for-{asked['nonce']}",
        "client_id": "client-1",
        **params,
    }
    sent = urlencode({k: v for k, v in given.items() if v is not None})
    return f"{info['redirectUri']}?{sent}"


async def come_back(info: dict, **params: str | None) -> int:
    """The browser, back at the address Protean listens on. Returns the status the listener answered."""
    return await asyncio.to_thread(status_of, address(info, **params))
