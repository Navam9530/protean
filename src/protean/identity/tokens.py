"""The GitHub token lives in <home>/keys/github.json (mode 0600, inside a 0700 folder). It never
leaves the backend: the API only ever says whether you are signed in.

The file holds `{"access_token", "scope"}` and, when the app's tokens expire (they do: 8 hours, and
a refresh token that lasts 6 months without use), also `refresh_token`, `expires_at` and
`refresh_expires_at` (seconds since 1970). A token without those never ends, as before. GitHub
retires a refresh token the moment it is used, so a renewal saves the new pair before anything
uses it (`integrations/github/client.py` does the renewing; this module only keeps and reads).
"""

import contextlib
import time

from protean import config
from protean.core.storage import read_json, write_json_atomic
from protean.identity import profile

_cache: dict | None = None  # the file is read once; save/delete keep it in step
_loaded = False


def reset_cache() -> None:
    global _cache, _loaded
    _cache, _loaded = None, False


def load_token() -> dict | None:
    """Returns {"access_token", "scope", ...}, or None when not signed in."""
    global _cache, _loaded
    if not _loaded:
        data = read_json(config.GITHUB_TOKEN_FILE)
        _cache = data if data and data.get("access_token") else None
        _loaded = True
    return _cache


def save_token(
    access_token: str,
    scope: str,
    refresh_token: str | None = None,
    expires_in: int | None = None,
    refresh_expires_in: int | None = None,
) -> None:
    """Step 11 of a sign-in, and R1 after every renewal: keep a token, with when it ends (seconds
    from now) if it does."""
    global _cache, _loaded
    now = time.time()
    data: dict = {"access_token": access_token, "scope": scope}
    if refresh_token:
        data["refresh_token"] = refresh_token
        if refresh_expires_in is not None:
            data["refresh_expires_at"] = now + refresh_expires_in
    if expires_in is not None:
        data["expires_at"] = now + expires_in
    write_json_atomic(config.GITHUB_TOKEN_FILE, data)
    _cache, _loaded = data, True


def expires_soon(token: dict, margin: float = 0) -> bool:
    """Whether the access token has ended, or ends within `margin` seconds. One that never ends,
    never does."""
    ends = token.get("expires_at")
    return ends is not None and time.time() + margin >= ends


def can_renew(token: dict) -> bool:
    """Whether the token has a refresh token that has not ended."""
    if not token.get("refresh_token"):
        return False
    ends = token.get("refresh_expires_at")
    return ends is None or time.time() < ends


def ended(token: dict) -> bool:
    """Whether the sign-in is over by the clock: the access token has ended and nothing can renew it."""
    return expires_soon(token) and not can_renew(token)


def delete_token() -> None:
    global _cache, _loaded
    with contextlib.suppress(FileNotFoundError):
        config.GITHUB_TOKEN_FILE.unlink()
    _cache, _loaded = None, True


def granted_scopes(token: dict) -> set[str]:
    return {s for s in token.get("scope", "").split(",") if s}


def current() -> dict | None:
    """The stored token, when signed in with GitHub (it may have ended: see `expires_soon`)."""
    return load_token() if profile.is_github() else None


def access_token() -> str | None:
    """The access token of a GitHub call, or None when not signed in with GitHub."""
    token = current()
    return token["access_token"] if token else None


def drop_token() -> None:
    """GitHub rejected the token (revoked, or ended with nothing to renew it): forget it and use the
    local profile."""
    delete_token()
    profile.clear_github()
