"""The tools stage of a save: an agent's tool definitions against its share of the window."""

import asyncio

import pytest

from protean.configuration import store as configuration_store
from protean.configuration.schemas import AgentConfig
from protean.core.errors import AppError
from protean.family.schemas import Family
from protean.runtime import tool_budget
from protean.runtime.mcp import Described

FAMILY = Family.model_validate(
    {
        "$schema": "https://agentsmp.com/schemas/family/v1.json",
        "schemaVersion": 1,
        "familyVersion": "0.1.0",
        "agents": {
            "id": "lead",
            "name": "Lead",
            "description": "Leads.",
            "mcps": [
                {
                    "id": "docs",
                    "managedBy": "external",
                    "url": "https://docs.example/mcp",
                    "disabledTools": ["drop"],
                    "toolAliases": {"find": "search"},
                }
            ],
            "sub-agents": [{"id": "helper", "name": "Helper", "description": "Helps."}],
        },
    }
)


def run(listed: tool_budget.Listed) -> list:
    async def go() -> list:
        return [e async for e in tool_budget.check(FAMILY, "me_crew", listed)]

    return asyncio.run(go())


def test_an_agent_is_given_its_own_tools_and_its_servers(home) -> None:
    lead = FAMILY.agents
    settings = configuration_store.resolve(
        "me_crew", "lead", AgentConfig(), has_skills=False
    )
    listed = {("lead", "docs"): [Described(n, "", {}) for n in ("find", "drop")]}
    names = [t["name"] for t in tool_budget.definitions(lead, settings, listed)]
    assert names == [
        "spawn",
        "fork",
        "resume",
        "list_agents",
        "release",
        "check_job",
        "cancel_job",
        "bash",
        "mcp__docs__search",
    ]


def test_tools_that_fit_pass_and_an_estimate_is_said(home) -> None:
    events = run({})
    assert events[-1][1]["state"] == "warning"  # no network in tests: estimated
    assert any("estimate" in d["message"] for e, d in events if e == "warning")


def test_a_tool_too_large_for_the_window_blocks(home) -> None:
    huge = Described("big", "x" * 500_000, {})  # over 10% of the model's 1,000,000
    with pytest.raises(AppError) as err:
        run({("lead", "docs"): [huge]})
    (issue,) = err.value.issues or []
    assert (issue["agentId"], issue["field"]) == ("lead", "toolBudgetPct")
