"""The blocks Protean keeps in an agent's prompt: the sub-agents it can call, the tools for working
with them, and the skills it can use.

What they list does not change while a family runs, so they are plain text in the prompt
(prompts/<agent-id>.md). Autosave and merge write them (`refresh`) when what they list changes;
the person may edit them.

Each block sits in its own tag, intro line included, so it can be found again:

    <sub_agents>   one line per sub-agent: its name and description
    <agent_tools>  one line per tool the agent has because it has sub-agents
    <skills>       the Agent Skills layout (agentskills.io), which Pi uses as well

A skill's `<location>` is relative to the family folder, where the commands an agent runs will
start.
"""

import re
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import Any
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


def sub_agents_block(agent: dict[str, Any]) -> str:
    """One line per sub-agent, by its name (a parent calls them by name); "" when there are none."""
    lines = []
    for child in agent.get("sub-agents") or []:
        name = _text(child.get("name")) or child.get("id")
        what = _text(child.get("description"))
        lines.append(f"- {name}: {what}" if what else f"- {name}")
    if not lines:
        return ""
    body = "\n".join(lines)
    return f"<{SUB_AGENTS}>\nYou can delegate work to these sub-agents:\n{body}\n</{SUB_AGENTS}>"


def _find(prompt: str, tag: str) -> re.Match[str] | None:
    return re.search(f"<{tag}>.*?</{tag}>", prompt, re.DOTALL)


def _block(prompt: str, tag: str) -> str | None:
    found = _find(prompt, tag)
    return found.group() if found else None


def set_block(prompt: str, tag: str, block: str) -> str:
    """The prompt with `block` in place of the one that is there, at the end when there is none yet,
    or (an empty `block`) with it taken out. The rest of the text stays as it is."""
    found = _find(prompt, tag)
    if not found:
        if not block:
            return prompt
        text = prompt.rstrip()
        return f"{text}\n\n{block}" if text else block
    before, after = prompt[: found.start()], prompt[found.end() :]
    if block:
        return before + block + after
    head, tail = before.rstrip(), re.sub(r"\A(?:[ \t]*\r?\n)+", "", after)
    return f"{head}\n\n{tail}" if head and tail else head or tail


def _agents(family: dict[str, Any]) -> Iterator[dict[str, Any]]:
    stack = [family.get("agents")]
    while stack:
        agent = stack.pop()
        if isinstance(agent, dict):
            yield agent
            stack += reversed(agent.get("sub-agents") or [])


def _skill_ids(agent: dict[str, Any]) -> list[str]:
    return [skill["id"] for skill in agent.get("skills") or []]


def refresh(
    folder: Path,
    before: dict[str, Any],
    family: dict[str, Any],
    prompts: dict[str, str],
    saved: dict[str, str] | None = None,
    rebuild: Collection[str] = (),
) -> dict[str, str]:
    """The prompts whose blocks are out of date, rewritten, by agent id; parents come first.

    A block is written when what it lists is not what it listed in `before`. With `saved` (the
    prompts on disk) a block is left alone when the one sent differs from the one there: the
    person changed it, or undid a change. An agent that is new (merged in, or given another id)
    keeps the blocks it has. `rebuild` names agents whose blocks are written whatever they hold.
    Ids must have been checked: skill folders are read by them."""
    was = {agent.get("id"): agent for agent in _agents(before)}
    changed: dict[str, str] = {}
    for agent in _agents(family):
        agent_id = agent["id"]
        sent = prompts.get(agent_id, "")
        old, forced = was.get(agent_id), agent_id in rebuild
        subs = agent.get("sub-agents") or []

        def kept(tag: str, sent: str = sent, agent_id: str = agent_id) -> bool:
            return saved is not None and _block(sent, tag) != _block(
                saved.get(agent_id, ""), tag
            )

        if old is None:
            sub = bool(subs) and not (
                _find(sent, SUB_AGENTS) and _find(sent, AGENT_TOOLS)
            )
            skills = bool(_skill_ids(agent)) and not _find(sent, SKILLS)
        else:
            sub = sub_agents_block(agent) != sub_agents_block(old) and not kept(
                SUB_AGENTS
            )
            skills = _skill_ids(agent) != _skill_ids(old) and not kept(SKILLS)

        text = sent
        if sub or forced:
            text = set_block(text, SUB_AGENTS, sub_agents_block(agent))
            # The tools block appears with the first sub-agent and goes with the last; in between
            # it is the person's.
            if not subs:
                text = set_block(text, AGENT_TOOLS, "")
            elif not _find(text, AGENT_TOOLS):
                text = set_block(text, AGENT_TOOLS, tools_block())
        if skills or forced:
            text = set_block(
                text, SKILLS, skills_block(folder, agent_id, _skill_ids(agent))
            )
        if text != sent:
            changed[agent_id] = text
    return changed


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
