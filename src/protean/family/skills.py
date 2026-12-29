"""What an agent is told of a skill: its name, description and where its SKILL.md is (the Agent
Skills layout, agentskills.io). Read when the agent is about to be told, so it is the current one."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from protean import config

# The front matter: a first line "---", then YAML, then a line "---".
_FRONT = re.compile(
    r"\A\ufeff?---[ \t]*\r?\n(?:(.*?)\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.DOTALL
)


@dataclass(frozen=True)
class SkillInfo:
    id: str
    name: str
    description: str
    location: Path  # of its SKILL.md, absolute


def read(folder: Path, agent_id: str, skill_id: str) -> SkillInfo | None:
    """The skill in `folder`'s skills/<agent-id>/<skill-id>/, or None without a readable SKILL.md.
    A skill attached to an agent is one it may use: Protean has no `/skill-name` commands, so the
    front matter field that keeps a skill from the model means nothing here."""
    file = folder / "skills" / agent_id / skill_id / "SKILL.md"
    if file.is_symlink() or not file.is_file():
        return None
    try:
        with file.open("rb") as f:
            text = f.read(config.SKILL_MD_READ_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return None
    fields, body = _split(text)
    # Claude Code's defaults for a SKILL.md that leaves them out: the folder's name, and the first
    # line of the text.
    return SkillInfo(
        id=skill_id,
        name=_one_line(fields.get("name")) or skill_id,
        description=_one_line(fields.get("description")) or _first_line(body),
        location=file.resolve(),
    )


def _split(text: str) -> tuple[dict, str]:
    """(the front matter's fields, the text after it). No front matter, or YAML that does not read
    as a mapping, gives no fields."""
    found = _FRONT.match(text)
    if not found:
        return {}, text
    body = text[found.end() :]
    try:
        fields = yaml.safe_load(found.group(1) or "")
    except yaml.YAMLError, ValueError:  # ValueError: a date like 2026-13-45
        return {}, body
    return (fields if isinstance(fields, dict) else {}), body


def _one_line(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _first_line(body: str) -> str:
    for line in body.splitlines():
        if line.strip():
            return _one_line(re.sub(r"^\s*#+\s*", "", line))
    return ""
