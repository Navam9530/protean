"""GitHub calls for signing in: device code, token poll, renewing a token and the user profile."""

from dataclasses import dataclass
from typing import Any

import httpx2

from protean import config
from protean.core import network

DEVICE_CODE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
USER_URL = "https://api.github.com/user"
JSON = {"Accept": "application/json"}


@dataclass(frozen=True)
class DeviceCode:
    device_code: str
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int


@dataclass(frozen=True)
class TokenPoll:
    """What the token endpoint answered, to a poll or to a renewal: a token, or `error` saying why not.

    A token that expires comes with a `refresh_token` and the seconds each of them lasts."""

    access_token: str | None = None
    scope: str = ""
    refresh_token: str | None = None
    expires_in: int | None = None  # None: the token never ends
    refresh_token_expires_in: int | None = None
    error: str | None = (
        None  # authorization_pending, slow_down, expired_token, access_denied, bad_refresh_token, ...
    )
    description: str = ""
    interval: int | None = None  # new interval, sent with slow_down


@dataclass(frozen=True)
class GithubUser:
    login: str
    avatar_url: str | None


class GithubUnavailable(Exception):
    """Network failure or GitHub 5xx. Usually transient."""


class GithubError(Exception):
    """GitHub answered with an error (e.g. Device Flow not enabled, token revoked)."""

    def __init__(self, code: str, description: str = "") -> None:
        super().__init__(description or code)
        self.code = code
        self.description = description or code

    @property
    def shown(self) -> str:
        """What to tell the person: GitHub's words, then its error code (words such as "please try
        again" alone do not say what to look up)."""
        if self.description == self.code:
            return self.code
        return f"{self.description} ({self.code})"


async def _send(method: str, url: str, **kwargs) -> dict:
    try:
        resp = await network.client().request(method, url, **kwargs)
        body = resp.json()
    except httpx2.HTTPError as exc:
        raise GithubUnavailable(str(exc) or type(exc).__name__) from exc
    except ValueError as exc:
        raise GithubUnavailable("GitHub returned a non-JSON response") from exc
    if resp.status_code >= 500:
        raise GithubUnavailable(f"GitHub returned {resp.status_code}")
    return body if isinstance(body, dict) else {}


async def request_device_code(scope: str) -> DeviceCode:
    """Step 4 of a sign-in (see modules/account/github_login.py): the codes, and how often to ask."""
    body = await _send(
        "POST",
        DEVICE_CODE_URL,
        data={"client_id": config.GITHUB_CLIENT_ID, "scope": scope},
        headers=JSON,
    )
    if "error" in body:
        raise GithubError(body["error"], body.get("error_description", ""))
    try:
        return DeviceCode(
            device_code=body["device_code"],
            user_code=body["user_code"],
            verification_uri=body["verification_uri"],
            expires_in=int(body["expires_in"]),
            interval=int(body.get("interval", 5)),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise GithubUnavailable("Unexpected device-code response from GitHub") from exc


def _seconds(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except TypeError, ValueError:
        return None


def _answer(body: dict) -> TokenPoll:
    """The token endpoint's answer, a token or an error, the same for a poll and a renewal."""
    if "access_token" in body:
        return TokenPoll(
            access_token=body["access_token"],
            scope=body.get("scope", ""),
            refresh_token=body.get("refresh_token") or None,
            expires_in=_seconds(body.get("expires_in")),
            refresh_token_expires_in=_seconds(body.get("refresh_token_expires_in")),
        )
    return TokenPoll(
        error=body.get("error", "unknown_error"),
        description=body.get("error_description", ""),
        interval=body.get("interval"),
    )


async def poll_token(device_code: str) -> TokenPoll:
    """Step 8: has the person approved the code? The answer is a token pair (step 9) or an error."""
    form = {
        "client_id": config.GITHUB_CLIENT_ID,
        "device_code": device_code,
        "grant_type": DEVICE_GRANT,
    }
    return _answer(await _send("POST", TOKEN_URL, data=form, headers=JSON))


async def renew_token(refresh_token: str) -> TokenPoll:
    """R1: trade a refresh token for a new pair. A token got by the device flow needs no client secret.
    GitHub retires the refresh token it is given, and says `bad_refresh_token` for one that has
    been used or has ended."""
    form = {
        "client_id": config.GITHUB_CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    return _answer(await _send("POST", TOKEN_URL, data=form, headers=JSON))


async def get_user(access_token: str) -> GithubUser:
    """Step 10: who the token belongs to."""
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body = await _send("GET", USER_URL, headers=headers)
    if "login" not in body:
        raise GithubError(
            "bad_user_response",
            body.get("message", "Unexpected /user response from GitHub"),
        )
    return GithubUser(login=body["login"], avatar_url=body.get("avatar_url"))
