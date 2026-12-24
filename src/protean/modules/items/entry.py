"""Which MCP server entry an endpoint is about: found in the family.json of a draft or a saved
family, with the values it keeps."""

from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from protean import config
from protean.core.errors import INVALID_REQUEST, NOT_FOUND, AppError
from protean.core.storage import read_json
from protean.family import values
from protean.family.folder import find_mcp
from protean.family.schemas import McpEntry
from protean.runtime.mcp import oauth


@dataclass(frozen=True)
class Found:
    server: McpEntry
    given: values.McpValues
    secrets: values.Secrets  # every value of the family, to keep them out of messages
    folder: Path  # where its commands run: the draft's or the family's own folder


def folder_of(scope: values.Scope, name: str) -> Path:
    """The folder of the draft or the family, which must exist."""
    folder = (config.DRAFTS_DIR if scope == "draft" else config.FAMILIES_DIR) / name
    if not (folder / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no {scope} named “{name}”.")
    return folder


def find(scope: values.Scope, name: str, agent_id: str, mcp_id: str) -> Found:
    folder = folder_of(scope, name)
    raw = find_mcp(read_json(folder / "family.json") or {}, agent_id, mcp_id)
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
    return Found(server, given, secrets, folder)


def sign_in_target(
    scope: values.Scope, name: str, agent_id: str, found: Found
) -> oauth.Target:
    target = oauth.target(scope, name, agent_id, found.server, found.given)
    if target is None:
        raise AppError(
            422,
            INVALID_REQUEST,
            "This server has no address, so there is nothing to sign in to.",
        )
    return target
