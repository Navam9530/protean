"""Which MCP server entry an endpoint is about: found in the family.json of a draft or a saved
family, with the values it keeps."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from protean import config
from protean.core.errors import INVALID_REQUEST, NOT_FOUND, AppError
from protean.core.storage import read_json
from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime import oauth


@dataclass(frozen=True)
class Found:
    target: oauth.Target
    server: McpEntry
    given: values.McpValues
    folder: Path  # where its commands run: the draft's or the family's own folder


def _raw(family: dict, agent_id: str, mcp_id: str) -> dict | None:
    stack = [family.get("agents")]
    while stack:
        agent = stack.pop()
        if not isinstance(agent, dict):
            continue
        if agent.get("id") == agent_id:
            for each in agent.get("mcps") or []:
                if isinstance(each, dict) and each.get("id") == mcp_id:
                    return each
        stack += agent.get("sub-agents") or []
    return None


def find(
    scope: Literal["draft", "family"], name: str, agent_id: str, mcp_id: str
) -> Found:
    folder = (config.DRAFTS_DIR if scope == "draft" else config.FAMILIES_DIR) / name
    family = read_json(folder / "family.json")
    if family is None:
        raise AppError(404, NOT_FOUND, f"There is no {scope} named “{name}”.")
    raw = _raw(family, agent_id, mcp_id)
    if raw is None:
        raise AppError(
            404, NOT_FOUND, f"“{agent_id}” has no MCP server called “{mcp_id}”."
        )
    try:
        server = McpEntry.model_validate(raw)
    except ValidationError:
        raise AppError(
            422, INVALID_REQUEST, "This MCP server is not set up correctly yet."
        ) from None
    given = (
        values.read(scope, name).mcps.get(agent_id, {}).get(mcp_id, values.McpValues())
    )
    target = oauth.target(scope, name, agent_id, server, given)
    if target is None:
        raise AppError(
            422,
            INVALID_REQUEST,
            "This server has no address, so there is nothing to sign in to.",
        )
    return Found(target, server, given, folder)
