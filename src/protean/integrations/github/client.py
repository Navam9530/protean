"""The one way Protean calls the GitHub API.

Every call goes through `request`, so the headers, the user's token and the failures (GitHub down,
the rate limit, a token that was revoked) are handled in one place. The token never leaves the
backend. Commits made with it are attributed to that account by GitHub.

The token ends after 8 hours, and is renewed here with its refresh token: before a call when it is
about to end, and once more when GitHub rejects it. A sign-in whose refresh token has ended too is
over (the token is dropped, as for a revoked one) and the person signs in again.
"""

import asyncio
import logging
from typing import Literal

import httpx2

from protean import config
from protean.core import network
from protean.core.errors import (
    GITHUB_ERROR,
    GITHUB_UNREACHABLE,
    NOT_SIGNED_IN,
    RATE_LIMITED,
    AppError,
)
from protean.identity import tokens
from protean.integrations.github import oauth

log = logging.getLogger(__name__)

API = "https://api.github.com"
JSON = "application/vnd.github+json"
RAW = "application/vnd.github.raw+json"
VERSION = "2022-11-28"

# GitHub retires a refresh token the moment it is used: two calls renewing at once would lose the
# pair. The first renews, the second finds the new token waiting for it.
_renewing = asyncio.Lock()


async def _renew(stale: str) -> str | None:
    """R1: a new access token to take the place of `stale`, which has ended or was rejected; None when
    it cannot be renewed (no refresh token, or it has ended too, and GitHub says so). The new pair
    is saved before anything uses it. Raises when GitHub cannot be asked: the sign-in is kept."""
    async with _renewing:
        current = tokens.current()
        if current is None:
            return None
        if current["access_token"] != stale:
            return current["access_token"]  # renewed meanwhile, by another call
        if not tokens.can_renew(current):
            return None
        try:
            granted = await oauth.renew_token(current["refresh_token"])
        except oauth.GithubUnavailable as exc:
            raise AppError(
                502,
                GITHUB_UNREACHABLE,
                "Could not reach GitHub. Check your connection.",
            ) from exc
        if not granted.access_token:
            if granted.error == "bad_refresh_token":
                return None
            log.warning(
                "GitHub would not renew the sign-in: %s (%s)",
                granted.description,
                granted.error,
            )
            raise AppError(
                502,
                GITHUB_ERROR,
                f"{granted.description} ({granted.error})"
                if granted.description
                else f"GitHub would not renew the sign-in ({granted.error}).",
            )
        still = tokens.current()
        if still is None or still["access_token"] != stale:
            # signed out, or in again, while GitHub was being asked: the new pair is not ours to keep
            return still["access_token"] if still else None
        tokens.save_token(
            granted.access_token,
            granted.scope or current.get("scope", ""),  # a renewal keeps the scopes
            granted.refresh_token,
            granted.expires_in,
            granted.refresh_token_expires_in,
        )
        return granted.access_token


async def _usable_token() -> str | None:
    """The token to send: None when not signed in, and one that is about to end is renewed first
    (R1, before the call)."""
    token = tokens.current()
    if token is None:
        return None
    if not tokens.expires_soon(token, config.GITHUB_REFRESH_MARGIN):
        return token["access_token"]
    fresh = await _renew(token["access_token"])
    if fresh is None:
        tokens.drop_token()  # it ended and cannot be renewed: the sign-in is over
    return fresh


async def request(
    method: str,
    path: str,
    *,
    auth: Literal["optional", "required"] = "optional",
    accept: str = JSON,
    params: dict | None = None,
    body: dict | None = None,
    stream: bool = False,
) -> httpx2.Response:
    """One call to `API + path`. Returns the response for any status the caller may handle itself
    (404, 409, 422 ...); GitHub being down, the rate limit and a lost sign-in are raised.

    auth="optional": the token is sent when there is one (higher rate limits). If GitHub rejects
    it, it is dropped and the call is retried anonymously, so browsing never breaks on a stale
    sign-in. auth="required": no token is a 401 `not_signed_in`, and so is a rejected one.
    A streamed response must be closed by the caller.
    """
    token = await _usable_token()  # R1 first, when the token is about to end
    if auth == "required" and not token:
        raise AppError(401, NOT_SIGNED_IN, "Sign in with GitHub to publish.")
    renewed = False
    while True:
        headers = {"Accept": accept, "X-GitHub-Api-Version": VERSION}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        http = network.client()
        try:
            # U: the API call, with the token as a bearer
            resp = await http.send(
                http.build_request(
                    method, f"{API}{path}", params=params, json=body, headers=headers
                ),
                stream=stream,
            )
        except httpx2.HTTPError as exc:
            raise AppError(
                502,
                GITHUB_UNREACHABLE,
                "Could not reach GitHub. Check your connection.",
            ) from exc
        if resp.status_code == 401 and token:
            await resp.aclose()
            if not renewed:  # R1 once more: it may have ended just now, or been retired by a renewal elsewhere
                fresh = await _renew(token)
                if fresh:
                    token, renewed = fresh, True
                    continue
            tokens.drop_token()
            if auth == "required":
                raise AppError(
                    401, NOT_SIGNED_IN, "GitHub rejected your sign-in. Sign in again."
                )
            token = None
            continue
        break
    limited = resp.status_code == 429 or (
        resp.status_code == 403 and resp.headers.get("x-ratelimit-remaining") == "0"
    )
    if limited:
        await resp.aclose()
        hint = "" if token else " Signing in with GitHub raises the limit."
        raise AppError(
            429,
            RATE_LIMITED,
            f"GitHub rate limit reached. Try again in a minute.{hint}",
        )
    if resp.status_code >= 500:
        await resp.aclose()
        raise AppError(502, GITHUB_UNREACHABLE, f"GitHub returned {resp.status_code}.")
    return resp
