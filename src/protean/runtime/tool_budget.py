"""The `tools` stage of a save: the definitions of every tool an agent is given (Protean's own and
those of its MCP servers) must fit in the share of its model's context window it allows them.

It comes after readiness, which is where the servers list their tools.
"""

import asyncio
import json
from collections.abc import AsyncGenerator

from protean.core.errors import INVALID_FAMILY, AppError
from protean.core.sse import Event
from protean.family import settings as settings_store
from protean.family.issue import Issue
from protean.family.schemas import Agent, Family, McpEntry, walk_agents
from protean.providers import connections as connections_store
from protean.providers import token_count
from protean.providers.adapter import takes
from protean.runtime import agent_info, builtin_tools

Listed = dict[
    tuple[str, str], list
]  # (agent, MCP server) -> its tools, as it lists them


def _served(server: McpEntry, tool) -> dict:
    """A server's tool as the model sees it: its name carries the server's id, so that no two
    can clash."""
    name = (server.tool_aliases or {}).get(tool.name, tool.name)
    schema = tool.schema or {}
    return {
        "name": f"mcp__{server.id}__{name}",
        "description": tool.description,
        "input_schema": {**schema, "type": "object"},
    }


def definitions(
    agent: Agent, bash: bool, listed: Listed, takes: frozenset[str] = frozenset()
) -> list[dict]:
    """Every tool `agent` is given; `takes` are the images and documents its model can be sent."""
    found: list[dict] = []
    if agent.sub_agents:
        found += builtin_tools.AGENT_TOOLS
    if bash:
        found.append(builtin_tools.bash(takes))
    for server in agent.mcps:
        off = set(server.disabled_tools or [])
        found += [
            _served(server, tool)
            for tool in listed.get((agent.id, server.id), [])
            if tool.name not in off
        ]
    return found


async def check(family: Family, name: str, listed: Listed) -> AsyncGenerator[Event]:
    """The events of the stage, ending in an AppError when an agent's tools do not fit."""
    stage = "tools"
    yield "stage", {"id": stage, "state": "running"}
    agents = []  # (agent, its budget in percent, what it runs with, tools)
    for agent in walk_agents(family.agents):
        cfg = settings_store.read("draft", name, agent.id)
        has_skills = bool(agent.skills)
        bash = agent_info.bash_on(cfg, has_skills=has_skills)
        info = agent_info.resolve(agent.id, cfg, has_skills=has_skills)
        sees = frozenset()
        if info.connection_id and info.model:  # set: the save checked
            sees = takes(connections_store.get(info.connection_id), info.model)
        if tools := definitions(agent, bash, listed, sees):
            agents.append((agent, agent_info.budget_pct(cfg), info, tools))

    asked: dict[tuple, asyncio.Task] = {}  # agents with the same tools are counted once
    gate = asyncio.Semaphore(4)

    async def count(connection_id: str, model: str, tools: list[dict]):
        async with gate:
            connection = connections_store.get(connection_id)
            return await token_count.count_tools(connection, model, tools)

    keys = []
    for _, _, info, tools in agents:
        at = (info.connection_id or "", info.model or "")  # set: the save checked
        key = (*at, json.dumps(tools, sort_keys=True))
        if key not in asked:
            asked[key] = asyncio.create_task(count(*at, tools))
        keys.append(key)
    try:
        await asyncio.gather(*asked.values())
    finally:  # the stream was closed, or one failed: none may be left running
        for task in asked.values():
            task.cancel()

    issues: list[Issue] = []
    estimated: set[str] = set()
    largest = 0
    for (agent, pct, info, tools), key in zip(agents, keys, strict=True):
        used, why = asked[key].result()
        largest = max(largest, used)
        if why:
            estimated.add(why)
        allowed = info.tool_budget_tokens
        if allowed is not None and used > allowed:
            about = "about " if why else ""
            issues.append(
                Issue(
                    severity="error",
                    kind="settings",
                    agent_id=agent.id,
                    field="toolBudgetPct",
                    message=f"Its tool definitions ({len(tools)}) take {about}{used:,} tokens, and "
                    f"the limit is {allowed:,} ({pct:g}% of the "
                    "context window). Raise the limit or give it fewer tools.",
                )
            )
    for why in sorted(estimated):
        yield (
            "warning",
            {"message": f"The size of some tool definitions is an estimate: {why}."},
        )
    if issues:
        n = len(issues)
        raise AppError(
            422,
            INVALID_FAMILY,
            f"The tools of {n} agent{' do' if n != 1 else ' does'} not fit in the context "
            "allowed for them.",
            [i.dump() for i in issues],
        )
    note = f"largest {largest:,} tokens" if agents else "no tools"
    yield (
        "stage",
        {"id": stage, "state": "warning" if estimated else "done", "note": note},
    )
