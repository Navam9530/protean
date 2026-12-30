"""What Protean adds to an agent's history: the system prompt and tools it starts with, what it
has (its skills), and that its last turn was cut off."""

import sqlite3
from xml.sax.saxutils import escape

from protean.chat import store
from protean.chat.schemas import (
    EntryData,
    HarnessData,
    HarnessKind,
    Listed,
    Prompt,
    SnapshotData,
    TextBlock,
    ToolCallBlock,
    ToolDef,
)
from protean.family.skills import SkillInfo
from protean.runtime import builtin_tools
from protean.runtime.agent_setup import Setup

STOPPED = "The user stopped you here. Anything unfinished was cut off."
CLOSED = "Protean closed while you were working: your last turn was cut off."
CUT_OFF = "Your last turn was cut off before it finished."
SKILLS_INTRO = (
    "The following skills provide specialized instructions for specific tasks. "
    "Load a skill's file when the task matches its description."
)


def tools(setup: Setup, served: list[ToolDef]) -> list[ToolDef]:
    """The tools the agent is given: Bash, and what its MCP servers list (`served`)."""
    built_in = [ToolDef(**builtin_tools.bash(setup.target.takes))] if setup.bash else []
    return [*built_in, *served]


def has_run(db: sqlite3.Connection, agent: str) -> bool:
    """Whether the agent was ever given its prompt and tools, as its first turn does."""
    prompt = store.prompt_in_use(db, agent)
    return prompt.system is not None or prompt.tools is not None


def before_turn(
    db: sqlite3.Connection, agent: str, setup: Setup, served: list[ToolDef]
) -> list[EntryData]:
    """The entries to write before an agent's turn, in order. `served` are its servers' tools,
    needed for its first turn only."""
    out: list[EntryData] = []
    if has_run(db, agent):
        offered = store.prompt_in_use(db, agent).tools or []
    else:  # its first turn
        offered = tools(setup, served)
        digest = store.add_prompt(db, Prompt(system=setup.instructions, tools=offered))
        out.append(SnapshotData(hash=digest))
    if _cut_off(db, agent):
        out.append(note("interrupted", CUT_OFF))
    if message := _skills(db, agent, setup, offered):
        out.append(message)
    return out


def note(kind: HarnessKind, text: str, listed: Listed | None = None) -> HarnessData:
    """A message Protean adds to a history."""
    return HarnessData(kind=kind, content=[TextBlock(text=text)], listed=listed)


def _cut_off(db: sqlite3.Connection, agent: str) -> bool:
    """Whether the agent's last turn ended part way, with no note of it (Protean was closed)."""
    for entry in store.latest(
        db, agent, ("user", "assistant", "tool_result", "harness")
    ):
        data = entry.data
        if data is None:
            return False
        if entry.type == "assistant":
            calls = any(isinstance(b, ToolCallBlock) for b in data.content)
            return data.stop == "tool_use" or (data.stop == "max_tokens" and calls)
        return not (entry.type == "harness" and data.kind == "interrupted")
    return False


def _skills(
    db: sqlite3.Connection, agent: str, setup: Setup, offered: list[ToolDef]
) -> HarnessData | None:
    """The list of skills, the first time and when it changes. A skill is read with bash, so an
    agent that was not given it is not told of any."""
    if not any(tool.name == "bash" for tool in offered):
        return None
    told = next(
        (
            entry.data.listed
            for entry in store.latest(db, agent, ("harness",))
            if entry.data and entry.data.listed
        ),
        None,
    )
    now = [skill.id for skill in setup.skills]
    listed = Listed(skills=now)
    if told is None:
        return (
            note("family", family_text(setup.skills), listed) if setup.skills else None
        )
    added = [s for s in setup.skills if s.id not in told.skills]
    removed = [i for i in told.skills if i not in now]
    if not added and not removed:
        return None
    return note("family_changed", changed_text(added, removed), listed)


def family_text(skills: list[SkillInfo]) -> str:
    return f"<family>\n{SKILLS_INTRO}\n{_available(skills)}\n</family>"


def changed_text(added: list[SkillInfo], removed: list[str]) -> str:
    lines = ["<family_changed>"]
    if added:
        lines += ["Skills added:", _available(added)]
    if removed:
        lines.append(f"Skills removed: {', '.join(removed)}.")
    lines += ["Everything else works as before.", "</family_changed>"]
    return "\n".join(lines)


def _available(skills: list[SkillInfo]) -> str:
    lines = ["<available_skills>"]
    for skill in skills:
        lines += ["  <skill>", f"    <name>{_xml(skill.name)}</name>"]
        if skill.description:
            lines.append(f"    <description>{_xml(skill.description)}</description>")
        lines += [f"    <location>{_xml(str(skill.location))}</location>", "  </skill>"]
    lines.append("</available_skills>")
    return "\n".join(lines)


def _xml(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})
