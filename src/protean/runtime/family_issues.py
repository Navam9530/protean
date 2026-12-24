"""Everything wrong, or worth fixing, in a draft or a saved family: its own issues (family/) and
this device's runtime settings (agent_info.py)."""

from pathlib import Path

from protean import config
from protean.core.storage import read_json
from protean.family.folder import read_prompts
from protean.family.issue import Issue
from protean.family.settings import Scope
from protean.family.validation.collect import collect
from protean.runtime import agent_info


def of(scope: Scope, name: str) -> list[Issue]:
    """Of what is on disk. Errors, which stop a save, come first."""
    root: Path = config.DRAFTS_DIR if scope == "draft" else config.FAMILIES_DIR
    folder = root / name
    family = read_json(folder / "family.json") or {}
    found = [
        *collect(folder, family, read_prompts(folder), scope, name),
        *agent_info.issues(scope, name, family),
    ]
    return sorted(found, key=lambda i: i.severity != "error")
