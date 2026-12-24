"""The `tools` stage of a save: the definitions of every tool an agent is given (Protean's own and
those of its MCP servers) must fit in the share of its model's context window it allows them.

It comes after readiness, which is where the servers list their tools.
"""

import asyncio
import json
from collections.abc import AsyncGenerator

from protean.configuration import store as configuration_store
from protean.configuration.schemas import Effective
from protean.core.errors import INVALID_FAMILY, AppError
from protean.core.sse import Event
from protean.family.issue import Issue
from protean.family.schemas import Agent, Family, McpEntry, walk_agents
from protean.models import store as models_store
from protean.models import tokens
from protean.runtime import builtin_tools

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


def definitions(agent: Agent, settings: Effective, listed: Listed) -> list[dict]:
    """Every tool `agent` is given."""
    found: list[dict] = []
    if agent.sub_agents:
        found += builtin_tools.AGENT_TOOLS
    if settings.bash.value:
        found.append(builtin_tools.BASH)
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
    agents = []  # (agent, settings, tools)
    for agent in walk_agents(family.agents):
        settings = configuration_store.resolve(
            name,
            agent.id,
            configuration_store.read(name, agent.id),
            has_skills=bool(agent.skills),
        )
        if tools := definitions(agent, settings, listed):
            agents.append((agent, settings, tools))

    asked: dict[tuple, asyncio.Task] = {}  # agents with the same tools are counted once
    gate = asyncio.Semaphore(4)

    async def count(connection_id: str, model: str, tools: list[dict]):
        async with gate:
            connection = models_store.get(connection_id)
            return await tokens.count_tools(connection, model, tools)

    keys = []
    for _, settings, tools in agents:
        at = (settings.connection_id.value, settings.model.value)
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
    for (agent, settings, tools), key in zip(agents, keys, strict=True):
        used, why = asked[key].result()
        largest = max(largest, used)
        if why:
            estimated.add(why)
        allowed = settings.tool_budget_tokens
        if allowed is not None and used > allowed:
            about = "about " if why else ""
            issues.append(
                Issue(
                    severity="error",
                    kind="settings",
                    agent_id=agent.id,
                    field="toolBudgetPct",
                    message=f"Its tool definitions ({len(tools)}) take {about}{used:,} tokens, and "
                    f"the limit is {allowed:,} ({settings.tool_budget_pct.value:g}% of the "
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
