"""The user's profile, kept in <home>/profile.json (not secret).

Stored as a plain dict with only what cannot be derived:
  source        None until the user chooses, then "hostname" or "github"
  github_login  set while source == "github"
  avatar_url    set while source == "github"
  openai_host_id  made when the first ChatGPT sign-in starts: an id of this installation, kept
                whoever is signed in (see `openai_host_id`)
The hostname owner is not stored; it is read from the OS whenever needed.
"""

import re
import socket
import uuid
from typing import Literal

from protean import config
from protean.core.errors import ALREADY_SIGNED_IN, AppError
from protean.core.schemas import CamelModel
from protean.core.storage import read_json, write_json_atomic

MAX_LEN = 39  # GitHub's username limit
FALLBACK = "local-user"


def sanitize_owner(raw: str) -> str:
    """Turn an OS hostname into a valid id prefix: lowercase letters, digits and hyphens only.

    No underscores (they separate owner from family name), and no domain suffix like ".local".
    """
    first_label = raw.strip().lower().split(".")[0]
    cleaned = re.sub(r"[^a-z0-9]+", "-", first_label).strip("-")[:MAX_LEN].strip("-")
    return cleaned or FALLBACK


def read_hostname_owner() -> str:
    try:
        return sanitize_owner(socket.gethostname())
    except OSError:
        return FALLBACK


class Profile(CamelModel):
    # None until the user makes the first-run choice (so there is no separate "onboarded" flag).
    source: Literal["hostname", "github"] | None
    owner: str  # id prefix: the sanitized hostname or the GitHub login, depending on `source`
    avatar_url: str | None = None


_cache: dict | None = None  # the file is read once; every write goes through _save


def reset_cache() -> None:
    global _cache
    _cache = None


def _load() -> dict:
    global _cache
    if _cache is None:
        _cache = read_json(config.PROFILE_FILE) or {}
    return _cache


# What stays in the profile whoever is signed in: it is about this installation, not about the user.
_KEPT = ("openai_host_id",)


def _kept() -> dict:
    stored = _load()
    return {k: stored[k] for k in _KEPT if k in stored}


def _save(profile: dict) -> None:
    global _cache
    write_json_atomic(config.PROFILE_FILE, profile)
    _cache = profile


def get() -> Profile:
    p = _load()
    source = p.get("source")
    owner = p["github_login"] if source == "github" else read_hostname_owner()
    return Profile(source=source, owner=owner, avatar_url=p.get("avatar_url"))


def is_github() -> bool:
    return _load().get("source") == "github"


def owns(owner: str) -> bool:
    """Whether a repo of `owner` is the signed-in GitHub user's (logins are case-insensitive)."""
    return is_github() and get().owner.lower() == owner.lower()


def skip_github() -> Profile:
    """First-run choice: use the OS hostname as the owner."""
    if is_github():
        raise AppError(409, ALREADY_SIGNED_IN, "Already signed in with GitHub.")
    _save({"source": "hostname", **_kept()})
    return get()


def set_github(login: str, avatar_url: str | None) -> Profile:
    _save(
        {
            "source": "github",
            "github_login": login,
            "avatar_url": avatar_url,
            **_kept(),
        }
    )
    return get()


def clear_github() -> Profile:
    """Logout: back to the local profile. Existing families keep their ids."""
    if is_github():
        _save({"source": "hostname", **_kept()})
    return get()


def openai_host_id() -> str:
    """The id of this installation that OpenAI is told at every ChatGPT sign-in, as `urn:uuid:<id>`.

    It is made the first time a sign-in starts, not before, and then kept: signing out of ChatGPT
    does not remove it (the next sign-in is from the same installation), and neither does signing in
    or out of GitHub. A value that is not a UUID (someone edited the file) is replaced."""
    stored = _load()
    current = stored.get("openai_host_id")
    if isinstance(current, str):
        try:
            if str(uuid.UUID(current)) == current:
                return current
        except ValueError:
            pass
    made = str(uuid.uuid4())
    _save({**stored, "openai_host_id": made})
    return made
