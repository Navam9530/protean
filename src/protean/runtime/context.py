"""What Protean adds to an agent's history: the system prompt and tools it starts with and takes
anew after a compaction, what it has (its sub-agents and skills), that it is a fork, and that its
last turn was cut off."""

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
from protean.family.schemas import Agent
from protean.family.skills import SkillInfo
from protean.runtime import builtin_tools
from protean.runtime.agent_setup import Setup

STOPPED = "The user stopped you here. Anything unfinished was cut off."
PARENT_STOPPED = "Your parent stopped you here. Anything unfinished was cut off."
CLOSED = "Protean closed while you were working: your last turn was cut off."
CUT_OFF = "Your last turn was cut off before it finished."
FORKED = (
    "You are a fork. Sub-agents and background commands from before this point did not come "
    "with you."
)
AGENTS_INTRO = (
    "You can hand work to these sub-agents with `create`, naming one in `from`:"
)
SKILLS_INTRO = (
    "The following skills provide specialized instructions for specific tasks. "
    "Load a skill's file when the task matches its description."
)
FINAL_ONLY = (  # to a sub-agent, which would otherwise think it serves the person
    "Only your final reply is returned to the sender, so put the full answer there."
)


def tools(setup: Setup, served: list[ToolDef], background: bool) -> list[ToolDef]:
    """The tools the agent is given: Protean's own, and what its MCP servers list (`served`).
    `background`: it and every agent above it are persistent."""
    built_in = builtin_tools.given(
        sub_agents=bool(setup.sub_agents),
        shell=setup.bash,
        background=background,
        takes=setup.target.takes,
    )
    return [*(ToolDef(**tool) for tool in built_in), *served]


def has_run(db: sqlite3.Connection, agent: str) -> bool:
    """Whether the agent was ever given its prompt and tools, as its first turn does (a fork has
    its source's)."""
    prompt = store.prompt_in_use(db, agent)
    return prompt.system is not None or prompt.tools is not None


def ran(db: sqlite3.Connection, agent: str) -> bool:
    """Whether a model ever answered the instance itself."""
    return any(
        entry.data and entry.data.model.connection
        for entry in store.own(db, agent, ("assistant",))
    )


def before_turn(
    db: sqlite3.Connection,
    agent: str,
    setup: Setup,
    served: list[ToolDef],
    listed: list[str],
    background: bool,
) -> list[EntryData]:
    """The entries to write before an agent's turn, in order. `served` are its servers' tools, and
    `listed` the servers that gave them, needed for its first turn only; `background` as for
    `tools`."""
    row = store.agent(db, agent)
    assert row
    forking = row.forked_from is not None and not any(
        entry.data and entry.data.kind == "fork"
        for entry in store.own(db, agent, ("harness",))
    )
    out: list[EntryData] = []
    if has_run(db, agent):
        in_use = store.prompt_in_use(db, agent)
        offered = in_use.tools or []
        # a persistent fork of a temporary agent may run in the background: its source could not
        if (
            forking
            and background
            and (setup.sub_agents or setup.bash)
            and not _offers_background(offered)
        ):
            mcp = [t for t in offered if t.source == "mcp"]
            offered = tools(setup, mcp, background)
            prompt = Prompt(tools=offered, servers=in_use.servers)
            out.append(SnapshotData(hash=store.add_prompt(db, prompt)))
    else:  # its first turn
        offered = tools(setup, served, background)
        prompt = Prompt(system=setup.instructions, tools=offered, servers=listed)
        out.append(SnapshotData(hash=store.add_prompt(db, prompt)))
    if forking:
        out.append(note("fork", FORKED))
    elif _cut_off(db, agent):
        out.append(note("interrupted", CUT_OFF))
    if message := _family(db, agent, setup, offered, sub=row.parent is not None):
        out.append(message)
    return out


def differs(in_use: Prompt, system: str, offered: list[ToolDef]) -> bool:
    """Whether an agent would be told something else than what it was last sent."""
    return system != in_use.system or _by_name(offered) != _by_name(in_use.tools or [])


def after_compaction(
    db: sqlite3.Connection,
    agent: str,
    setup: Setup,
    served: list[ToolDef],
    listed: list[str],
    background: bool,
) -> list[EntryData]:
    """What follows a compaction, before what still runs: the latest prompt and tools, if they
    changed, and what the agent has, said again. Parameters as for `before_turn`."""
    row = store.agent(db, agent)
    assert row
    in_use = store.prompt_in_use(db, agent)
    offered = tools(setup, served, background)
    out: list[EntryData] = []
    system = setup.instructions if setup.instructions != in_use.system else None
    new_tools = _by_name(offered) != _by_name(in_use.tools or [])
    new_servers = set(listed) != set(in_use.servers or [])
    if system is not None or new_tools or new_servers:
        prompt = Prompt(system=system)
        if new_tools or new_servers:
            prompt = Prompt(system=system, tools=offered, servers=listed)
        out.append(SnapshotData(hash=store.add_prompt(db, prompt)))
    if message := family(setup, offered, sub=row.parent is not None):
        out.append(message)
    return out


def family(setup: Setup, offered: list[ToolDef], *, sub: bool) -> HarnessData | None:
    """What the agent has, in full: its sub-agents, once it has the tool to create them, its
    skills, which it reads with bash, and, for a sub-agent, what of its work is returned."""
    names = {tool.name for tool in offered}
    agents = setup.sub_agents if "create" in names else ()
    skills = setup.skills if "bash" in names else []
    if not (agents or skills or sub):
        return None
    listed = Listed(sub_agents=[a.name for a in agents], skills=[s.id for s in skills])
    return note("family", family_text(agents, skills, sub), listed)


def note(
    kind: HarnessKind,
    text: str,
    listed: Listed | None = None,
    about: str | None = None,
) -> HarnessData:
    """A message Protean adds to a history."""
    content = [TextBlock(text=text)]
    return HarnessData(kind=kind, content=content, listed=listed, about=about)


def _by_name(offered: list[ToolDef]) -> list[ToolDef]:
    return sorted(offered, key=lambda t: t.name)


def _offers_background(offered: list[ToolDef]) -> bool:
    return any(
        t.source == "builtin" and "background" in t.input_schema.get("properties", {})
        for t in offered
    )


def _cut_off(db: sqlite3.Connection, agent: str) -> bool:
    """Whether the agent's last turn ended part way, with no note of it (Protean was closed)."""
    for entry in store.latest(
        db, agent, ("user", "assistant", "tool_result", "harness")
    ):
        data = entry.data
        if data is None:
            return False
        if entry.type == "harness":
            if data.kind == "interrupted":
                return False
            continue  # other notes do not say how the turn ended
        if entry.type == "assistant":
            calls = any(isinstance(b, ToolCallBlock) for b in data.content)
            return data.stop == "tool_use" or (data.stop == "max_tokens" and calls)
        return True
    return False


def _family(
    db: sqlite3.Connection,
    agent: str,
    setup: Setup,
    offered: list[ToolDef],
    *,
    sub: bool,
) -> HarnessData | None:
    """What the agent has, told at first and when it changes: its sub-agents, once it has the
    tool to create them, and its skills, which it reads with bash. A sub-agent is also told what
    of its work is returned."""
    names = {tool.name for tool in offered}
    agents = setup.sub_agents if "create" in names else ()
    skills = setup.skills if "bash" in names else []
    told = next(
        (
            entry.data.listed
            for entry in store.latest(db, agent, ("harness",))
            if entry.data and entry.data.listed
        ),
        None,
    )
    listed = Listed(sub_agents=[a.name for a in agents], skills=[s.id for s in skills])
    if told is None:
        return family(setup, offered, sub=sub)
    new_agents = [a for a in agents if a.name not in told.sub_agents]
    gone_agents = [n for n in told.sub_agents if n not in listed.sub_agents]
    added = [s for s in skills if s.id not in told.skills]
    removed = [i for i in told.skills if i not in listed.skills]
    if not (new_agents or gone_agents or added or removed):
        return None
    templates = {a.id for a in setup.sub_agents}
    dead = [
        a.name
        for a in store.agents(db)
        if a.parent == agent and a.released is None and a.template not in templates
    ]
    text = changed_text(new_agents, gone_agents, dead, added, removed)
    return note("family_changed", text, listed)


def family_text(agents: tuple[Agent, ...], skills: list[SkillInfo], sub: bool) -> str:
    lines = ["<family>"]
    if agents:
        lines += [AGENTS_INTRO, _agents(agents)]
    if skills:
        lines += [SKILLS_INTRO, _available(skills)]
    if sub:
        lines.append(FINAL_ONLY)
    return "\n".join([*lines, "</family>"])


def changed_text(
    new_agents: list[Agent],
    gone_agents: list[str],
    dead: list[str],
    added: list[SkillInfo],
    removed: list[str],
) -> str:
    lines = ["<family_changed>"]
    if new_agents:
        lines += ["Sub-agents added:", _agents(new_agents)]
    if gone_agents:
        lines.append(f"Sub-agents removed: {', '.join(gone_agents)}.")
    if dead:
        lines.append(
            f"Your instances {', '.join(dead)} can no longer be resumed or forked."
        )
    if added:
        lines += ["Skills added:", _available(added)]
    if removed:
        lines.append(f"Skills removed: {', '.join(removed)}.")
    lines += ["Everything else works as before.", "</family_changed>"]
    return "\n".join(lines)


def _agents(agents: tuple[Agent, ...] | list[Agent]) -> str:
    lines = ["<available_agents>"]
    for agent in agents:
        lines += [
            "  <agent>",
            f"    <name>{_xml(agent.name)}</name>",
            f"    <description>{_xml(' '.join(agent.description.split()))}</description>",
            "  </agent>",
        ]
    lines.append("</available_agents>")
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
