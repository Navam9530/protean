import logging
from typing import Literal

from fastapi import APIRouter
from pydantic import ValidationError

from protean import config
from protean.core.errors import INVALID_REQUEST, MCP_FAILED, NOT_FOUND, AppError
from protean.core.patterns import ItemId, Name
from protean.core.storage import read_json
from protean.family import values
from protean.family.folder import find_mcp
from protean.family.schemas import McpEntry
from protean.modules.mcptools.schemas import Tool, Tools, params_of
from protean.runtime import readiness
from protean.runtime.failure import Failure

log = logging.getLogger(__name__)
router = APIRouter(prefix="/mcp-tools", tags=["mcp-tools"])


@router.post("/{scope}/{name}/{agent_id}/{mcp_id}", response_model=Tools)
async def list_tools(
    scope: Literal["draft", "family"],
    name: Name,
    agent_id: ItemId,
    mcp_id: ItemId,
) -> Tools:
    """Connect to an MCP server and list its tools, with what each one takes. A server Protean
    starts is started, in its folder and with its values, as it would run; then it is stopped.
    Tools are listed, never called. Nothing is stored: the lists are the server's, and vary by
    account. 422 `mcp_failed` (with the reason) when it cannot be reached."""
    from protean.runtime import mcp

    folder = (config.DRAFTS_DIR if scope == "draft" else config.FAMILIES_DIR) / name
    family = read_json(folder / "family.json")
    if family is None:
        raise AppError(404, NOT_FOUND, f"There is no {scope} named “{name}”.")
    raw = find_mcp(family, agent_id, mcp_id)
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
    secrets = values.read(scope, name)
    given = secrets.mcps.get(agent_id, {}).get(mcp_id, values.McpValues())
    more: list[str] = []
    try:
        probed = await readiness.reach(
            scope, folder, name, agent_id, server, given, more
        )
    except Failure as failed:
        raise AppError(
            422, MCP_FAILED, readiness.masker(secrets, more)(failed.message)
        ) from None
    except (
        Exception
    ) as exc:  # the answer to the person is the reason, not a stack trace
        log.exception(
            "Listing the tools of %s of %s failed unexpectedly", mcp_id, agent_id
        )
        message = f"It could not be reached: {type(exc).__name__}: {exc}"
        raise AppError(
            422, MCP_FAILED, readiness.masker(secrets, more)(message)
        ) from None
    assert isinstance(probed, mcp.Probed)
    return Tools(
        server=probed.server,
        tools=[
            Tool(name=t.name, description=t.description, params=params_of(t.schema))
            for t in probed.described
        ],
    )
