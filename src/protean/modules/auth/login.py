"""Signing in with GitHub (Device Flow), as a stream.

`sign_in` asks GitHub for a code and tells the UI (`code`); the person approves it on GitHub; and
the stream polls GitHub, as the flow requires, until it is approved. It ends with `done` (the
profile), or with an `error`. The token never leaves the backend. The stream is the sign-in:
closing it ends it, so nothing keeps polling for a person who went away.

Only one sign-in can run at a time, so a flag says whether one does.

The steps of a sign-in (the comments in the code say "Step N" for these numbers; GitHub is
github.com, the device and token endpoints and its pages; GitHub API is api.github.com):

   UI                 Backend              GitHub             GitHub API             Browser
    |                    |                    |                    |                    |
 1  |-- window.open: a blank tab, inside the click (else a popup blocker stops it) ---->|
 2  |-- sign-in stream ->|                    |                    |                    |
 3  |                    | - already signed in? a sign-in already going on?
 4  |                    |-- device code ---->|                    |                    |
    |                    |<-- codes, interval |                    |                    |
 5  |<-- code event -----|                    |                    |                    |
 6  |-- point the blank tab at github.com/login/device, show the code ----------------->|
 7  |                    |                    |<-- sign in, type the code, Allow -------|
    |                    |                    | github.com knows you by your own login cookie
 8  |                    |-- poll token ----->|                    |                    |
    |                    | each `interval` s: pending, slow_down (+5 s), access_denied, expired_token
 9  |                    |<-- token pair -----|                    |                    |
    |                    | an access token (8 h) and a refresh token (6 months); `scope` as granted
10  |                    |-- GET /user, Bearer token ------------->|                    |
    |                    |<-- login, avatar_url -------------------|                    |
11  |                    | - keep the token (keys/github.json) and the profile (profile.json)
12  |<-- done event -----|                    |                    |                    |
    | - load the profile, close the dialog

later, no browser:
 U  |                    |-- API call, Bearer -------------------->|                    |
    |                    |<-- 200, or 401 -> R1 -------------------|                    |
R1  |                    |-- renew token ---->|                    |                    |
    |                    | before a call if the token ends within 60 s, and on a 401; no client secret
    |                    |<-- new token pair -|                    |                    |
    |                    | or bad_refresh_token: the sign-in is over, the token is dropped (sign in again)
R2  |                    | - Sign out: delete the token file, back to the local profile (not revoked)

The backend polls GitHub (steps 8-9) because the device flow has no other way to learn that the
person approved; the UI does not poll, it is told (steps 5 and 12). The token ends after 8 hours and is
renewed with its refresh token by `integrations/github/client.py` (R1), which asks GitHub for a new
pair without a client secret, as a token got by this flow needs none. R2 is `logout`.
"""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator

from protean import config
from protean.core.errors import (
    ALREADY_SIGNED_IN,
    BUSY,
    GITHUB_ERROR,
    GITHUB_UNREACHABLE,
    LOGIN_DENIED,
    LOGIN_EXPIRED,
    AppError,
)
from protean.core.sse import Event
from protean.identity import profile, tokens
from protean.identity.profile import Profile
from protean.integrations.github import oauth
from protean.integrations.github.oauth import DeviceCode, TokenPoll

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_FAILURES = 5
SLOW_DOWN_STEP = 5  # GitHub: add 5 seconds when it says slow_down

_going = False  # a sign-in is being done


async def sign_in() -> AsyncGenerator[Event]:
    """Events: `code` ({userCode, verificationUri, expiresIn}) when the person is to approve it;
    then `done` ({profile}) or an error (`already_signed_in`, `busy`, `github_unreachable`,
    `github_error`, `login_denied`, `login_expired`)."""
    global _going
    # Step 2 arrived (the route opened this stream). Step 3: already signed in? one going on?
    scopes = sorted(config.GITHUB_SCOPES)
    token = tokens.load_token()
    if token and profile.is_github():
        if tokens.ended(token):
            tokens.drop_token()  # nothing is left to renew it with: sign in afresh
        elif set(scopes) <= tokens.granted_scopes(token):
            raise AppError(409, ALREADY_SIGNED_IN, "Already signed in with GitHub.")
    if _going:
        raise AppError(409, BUSY, "A GitHub sign-in is already going on.")
    _going = True
    try:
        try:
            # Step 4: ask GitHub for a device code (for us) and a user code (for the person)
            device = await oauth.request_device_code(" ".join(scopes))
        except oauth.GithubUnavailable as exc:
            log.warning("Could not get a device code from GitHub: %s", exc)
            raise AppError(
                502,
                GITHUB_UNREACHABLE,
                "Could not reach GitHub. Check your connection.",
            ) from exc
        except oauth.GithubError as exc:
            log.warning(
                "GitHub refused the device code: %s (%s)", exc.description, exc.code
            )
            raise AppError(502, GITHUB_ERROR, exc.shown) from exc
        # Step 5: tell the UI, which shows the code and sends the person to GitHub (steps 6-7)
        yield (
            "code",
            {
                "userCode": device.user_code,
                "verificationUri": device.verification_uri,
                "expiresIn": device.expires_in,
            },
        )
        granted = await _approved(device)  # steps 8-9
        signed_in = await _complete(granted)  # steps 10-11
        yield "done", {"profile": signed_in.model_dump(by_alias=True)}  # step 12
    finally:
        _going = False


async def logout() -> Profile:
    """R2: forget the token and fall back to the local profile. The token is not revoked at GitHub
    (that needs the app's client secret); the person can remove Protean under GitHub's settings."""
    tokens.delete_token()
    return profile.clear_github()


async def _approved(device: DeviceCode) -> TokenPoll:
    """Steps 8-9: poll GitHub until the person has approved the code. The pace is GitHub's (`interval`,
    which grows when it says `slow_down`); a lost connection is borne a few times."""
    deadline = time.monotonic() + device.expires_in
    interval: float = device.interval
    failures = 0
    while True:
        await asyncio.sleep(max(interval, config.GITHUB_MIN_POLL_INTERVAL))
        if time.monotonic() >= deadline:
            raise _expired()
        try:
            result = await oauth.poll_token(device.device_code)  # step 8
        except oauth.GithubUnavailable:
            failures += 1
            if failures >= MAX_CONSECUTIVE_FAILURES:
                raise AppError(
                    502, GITHUB_UNREACHABLE, "Lost connection to GitHub."
                ) from None
            continue
        failures = 0
        if result.access_token:
            return result  # step 9: the token pair
        match result.error:
            case "authorization_pending":
                pass
            case "slow_down":
                interval = (
                    result.interval
                    if result.interval is not None
                    else interval + SLOW_DOWN_STEP
                )
            case "access_denied":
                raise AppError(403, LOGIN_DENIED, "You denied the request on GitHub.")
            case "expired_token":
                raise _expired()
            case other:
                log.warning(
                    "GitHub rejected the login: %s (%s)", result.description, other
                )
                raise AppError(
                    502, GITHUB_ERROR, f"GitHub rejected the login ({other})."
                )


def _expired() -> AppError:
    return AppError(410, LOGIN_EXPIRED, "The code expired before it was approved.")


async def _complete(granted: TokenPoll) -> Profile:
    """Steps 10-11: the token is granted: read the GitHub profile, then save token and profile together."""
    assert granted.access_token
    try:
        user = await oauth.get_user(granted.access_token)  # step 10
    except oauth.GithubUnavailable, oauth.GithubError:
        log.exception("Could not fetch the GitHub profile after login")
        raise AppError(
            502, GITHUB_ERROR, "Signed in, but could not read your GitHub profile."
        ) from None
    tokens.save_token(  # step 11
        granted.access_token,
        granted.scope,
        granted.refresh_token,
        granted.expires_in,
        granted.refresh_token_expires_in,
    )
    try:
        return profile.set_github(user.login, user.avatar_url)
    except Exception:
        tokens.delete_token()  # don't leave a token without a matching profile
        raise
