"""The blocks Protean keeps in an agent's prompt: the sub-agents it can call, the tools for working
with them, and the skills it can use.

What they list does not change while a family runs, so they are plain text in the prompt
(prompts/<agent-id>.md). The UI writes them when a sub-agent or a skill is added or removed, and
the person may edit them; a block is written again when what it lists changes. The sub-agents
block is built by the UI from what it already has. This module builds the other two, which need the
backend: the tools block (the same for every parent) and the skills block (its text comes from each
skill's SKILL.md).

Each block sits in its own tag, intro line included, so it can be found again:

    <sub_agents>   one line per sub-agent: its name and description
    <agent_tools>  one line per tool the agent has because it has sub-agents
    <skills>       the Agent Skills layout (agentskills.io), which Pi uses as well

A skill's `<location>` is relative to the family folder, where the commands an agent runs will
start. The tag names are in the UI as well (ui/src/state/promptSections.ts).
"""

import re
from pathlib import Path
from xml.sax.saxutils import escape

import yaml

from protean import config

SUB_AGENTS = "sub_agents"
AGENT_TOOLS = "agent_tools"
SKILLS = "skills"

# What an agent with sub-agents can do with them, one line each in its prompt.
TOOLS = (
    (
        "spawn",
        "Create an instance of a sub-agent from its template and send it a query.",
    ),
    (
        "fork",
        "Create an instance by copying an existing one, message history included, and send it a query.",
    ),
    ("resume", "Send a new query to an instance you already created."),
    ("list_agents", "List the sub-agent templates and the instances that exist."),
    ("release", "Delete an instance you no longer need."),
    ("check_job", "Check whether a background job has finished, and get its result."),
    ("cancel_job", "Stop a background job."),
)

SKILLS_INTRO = (
    "The following skills provide specialized instructions for specific tasks. "
    "Load a skill's file when the task matches its description."
)

_BLOCKS = re.compile(
    "|".join(f"<{tag}>.*?</{tag}>" for tag in (SUB_AGENTS, AGENT_TOOLS, SKILLS)),
    re.DOTALL,
)
# The front matter: a first line "---", then YAML, then a line "---".
_FRONT = re.compile(r"\A﻿?---[ \t]*\r?\n(?:(.*?)\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def without_blocks(prompt: str) -> str:
    """The prompt as the person wrote it, with the three blocks taken out."""
    return _BLOCKS.sub("", prompt)


def tools_block() -> str:
    lines = "\n".join(f"- {name}: {what}" for name, what in TOOLS)
    return f"<{AGENT_TOOLS}>\nUse these tools to work with them:\n{lines}\n</{AGENT_TOOLS}>"


def skills_block(folder: Path, agent_id: str, skill_ids: list[str]) -> str:
    """The block for an agent's skills, or "" when none of them can be listed. `folder` is where
    skills/<agent-id>/<skill-id>/SKILL.md are read: a draft or a saved family."""
    entries = [_entry(folder, agent_id, skill_id) for skill_id in skill_ids]
    listed = [entry for entry in entries if entry]
    if not listed:
        return ""
    body = "\n".join(listed)
    return (
        f"<{SKILLS}>\n{SKILLS_INTRO}\n<available_skills>\n{body}\n</available_skills>\n"
        f"</{SKILLS}>"
    )


def _entry(folder: Path, agent_id: str, skill_id: str) -> str | None:
    """One <skill>, or None for a skill without a readable SKILL.md. A skill that is attached to
    an agent is one the agent may use: Protean has no `/skill-name` commands, so the front matter
    field that keeps a skill from the model (`disable-model-invocation`) means nothing here."""
    where = f"skills/{agent_id}/{skill_id}/SKILL.md"
    file = folder / where
    if file.is_symlink() or not file.is_file():
        return None
    try:
        with file.open("rb") as f:
            text = f.read(config.SKILL_MD_READ_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return None
    fields, body = _split(text)
    # Claude Code's defaults for a SKILL.md that leaves them out: the folder name, and the first
    # non-empty line of the text.
    name = _text(fields.get("name")) or skill_id
    description = _text(fields.get("description")) or _first_line(body)
    lines = ["  <skill>", f"    <name>{_xml(name)}</name>"]
    if description:
        lines.append(f"    <description>{_xml(description)}</description>")
    lines += [f"    <location>{_xml(where)}</location>", "  </skill>"]
    return "\n".join(lines)


def _split(text: str) -> tuple[dict, str]:
    """(the front matter's fields, the text after it). No front matter, or YAML that does not
    read as a mapping, gives no fields: Claude Code loads such a skill with its defaults."""
    found = _FRONT.match(text)
    if not found:
        return {}, text
    body = text[found.end() :]
    try:
        fields = yaml.safe_load(found.group(1) or "")
    except yaml.YAMLError, ValueError:  # ValueError: a date like 2026-13-45
        return {}, body
    return (fields if isinstance(fields, dict) else {}), body


def _text(value: object) -> str:
    """A string field on one line, or "" for anything else."""
    return " ".join(value.split()) if isinstance(value, str) else ""


def _first_line(body: str) -> str:
    for line in body.splitlines():
        if line.strip():
            return _text(re.sub(r"^\s*#+\s*", "", line))
    return ""


def _xml(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})
