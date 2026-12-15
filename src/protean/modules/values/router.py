"""Asking for the values of one MCP server, skill or hook: what the editor's eye button does.

A draft or a family never answers with its values, only with which names have one (`stored`).
These routes are the one way to read them, one entry at a time. They are POST so that the origin
check of the local guard covers them, as it does every request that changes something.
"""

from typing import Literal

from fastapi import APIRouter

from protean import config
from protean.core.errors import NOT_FOUND, AppError
from protean.core.patterns import ItemId, Name
from protean.family import values
from protean.family.values import McpValues

router = APIRouter(prefix="/values", tags=["values"])
Scope = Literal["draft", "family"]
WHERE = "/{scope}/{name}/{agent_id}"


def _exists(scope: Scope, name: str) -> None:
    root = config.DRAFTS_DIR if scope == "draft" else config.FAMILIES_DIR
    if not (root / name / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no {scope} named “{name}”.")


@router.post(WHERE + "/mcps/{mcp_id}", response_model=McpValues)
async def mcp_values(
    scope: Scope, name: Name, agent_id: ItemId, mcp_id: ItemId
) -> McpValues:
    """The header and environment values of one MCP server, and the secret of its OAuth client if
    it has one. Empty when it has none. The tokens of a sign-in are never part of it."""
    _exists(scope, name)
    return values.entry_mcp(scope, name, agent_id, mcp_id)


@router.post(WHERE + "/skills/{skill_id}", response_model=dict[str, str])
async def skill_values(
    scope: Scope, name: Name, agent_id: ItemId, skill_id: ItemId
) -> dict[str, str]:
    """The environment values of one skill, name -> value. Empty when it has none."""
    _exists(scope, name)
    return values.entry_env(scope, name, "skills", agent_id, skill_id)


@router.post(WHERE + "/hooks/{hook_id}", response_model=dict[str, str])
async def hook_values(
    scope: Scope, name: Name, agent_id: ItemId, hook_id: ItemId
) -> dict[str, str]:
    """The environment values of one hook, name -> value. Empty when it has none."""
    _exists(scope, name)
    return values.entry_env(scope, name, "hooks", agent_id, hook_id)
