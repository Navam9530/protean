"""What a server of a family is started or reached with on this device: its values, its address,
its headers and its sign-in. The same for the check before a save and for a chat.

Nothing here imports the MCP SDK until a server is prepared.
"""

from dataclasses import dataclass
from pathlib import Path

import httpx2

from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime.environment import child_env
from protean.runtime.mcp import headers as headers_of
from protean.runtime.mcp import oauth
from protean.runtime.mcp.failure import Failure


@dataclass
class Launch:
    entry: McpEntry  # as it is started: a server Protean runs has its address
    folder: Path  # where its command runs
    env: dict[str, str]
    headers: dict[str, str]
    auth: httpx2.Auth | None


async def prepare(
    scope: values.Scope,
    name: str,
    agent_id: str,
    server: McpEntry,
    given: values.McpValues,
    folder: Path,
    secrets: list[str],
) -> Launch:
    """`folder` is the family's (a draft's or a saved one's). What must not show in a message
    (headers, tokens) is added to `secrets` as it is found. Raises `Failure`."""
    from protean.runtime.mcp import client

    env = {
        n: given.server_env[n] for n in server.server_env or [] if n in given.server_env
    }
    for var, value in env.items():
        if "\0" in value:
            raise Failure("serverEnv", f"The value of {var} contains a NUL character.")
    server = client.started(server, env)  # now a local server has its address
    where = folder / "mcps" / agent_id / server.cwd if server.cwd else folder
    headers = await headers_of.assemble(server, given, folder)
    secrets += [v for v in headers.values() if len(v) >= 4]
    auth = None
    signing = oauth.target(scope, name, agent_id, server, given)
    if signing and not headers_of.has_authorization(headers):
        auth = oauth.auth_for(signing)
        secrets += oauth.secrets_of(signing)
    return Launch(server, where, child_env(env), headers, auth)
