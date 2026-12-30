"""What is inside an agent of a family: the values of its MCP servers, skills and hooks, signing
in to a server, listing the agent's tools and a server's, and showing a folder. Each acts on the
current copy of the family: its draft when there is one, else the saved family."""

import contextlib
import logging
from collections.abc import AsyncGenerator
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Response
from fastapi.responses import StreamingResponse

from protean.core.errors import (
    BUSY,
    INVALID_REQUEST,
    MCP_FAILED,
    NOT_FOUND,
    AppError,
)
from protean.core.patterns import ItemId, Name
from protean.core.sse import Event, sse_response
from protean.core.storage import read_json
from protean.family import settings as settings_store
from protean.family import values
from protean.family.folder import agent_dicts, current
from protean.modules.items import entry
from protean.modules.items import reveal as folders
from protean.modules.items.schemas import (
    BuiltIn,
    BuiltInParam,
    BuiltIns,
    Pasted,
    RevealRequest,
    Tool,
    Tools,
    Value,
    params_of,
)
from protean.providers import connections as connections_store
from protean.providers.adapter import takes
from protean.runtime import agent_info, builtin_tools, family_issues, readiness
from protean.runtime.mcp import oauth, signin
from protean.runtime.mcp.failure import Failure

log = logging.getLogger(__name__)
router = APIRouter(prefix="/families/{name}", tags=["items"])
SERVER = "/agents/{agent_id}/mcps/{mcp_id}"


# ---- values: what the editor's eye button asks for. POST, so that the origin check of the local
# guard covers it: a draft or a family never answers with its values.


@router.post(
    "/agents/{agent_id}/{kind}/{item_id}/values/{group}/{key}", response_model=Value
)
async def one_value(
    name: Name,
    agent_id: ItemId,
    kind: Literal["mcps", "skills", "hooks"],
    item_id: ItemId,
    group: values.Group,
    key: Annotated[str, Path(max_length=256)],  # only looked up, never a path
) -> Value:
    """One value, by its name; null when none is kept. A server has "headers", "env" and "oauth"
    (whose one name is `clientSecret`); a skill or hook has "env". The tokens of a sign-in are
    never part of it."""
    if kind != "mcps" and group != "env":
        raise AppError(422, INVALID_REQUEST, "A skill or hook has only “env” values.")
    scope = current(name)
    entry.folder_of(scope, name)
    return Value(value=values.one(scope, name, kind, agent_id, item_id, group, key))


# ---- signing in to an MCP server


@router.post(SERVER + "/sign-in")
async def sign_in(name: Name, agent_id: ItemId, mcp_id: ItemId) -> StreamingResponse:
    """Sign in to the server, streaming the progress.

    Events: `url` ({authorizationUrl, scope, server, redirectUri}: the person is to open it), then
    one `done` ({state, scope, expiresAt, tools, issues}) or one `error` (`sign_in_failed`, or
    `busy` when the server is already being signed in to). The stream is the sign-in: closing it
    ends it.
    """
    scope = current(name)
    found = entry.find(scope, name, agent_id, mcp_id)
    target = entry.sign_in_target(scope, name, agent_id, found)

    async def events() -> AsyncGenerator[Event]:
        # aclosing: a stream that is closed ends the sign-in right then
        async with contextlib.aclosing(
            signin.sign_in(target, found.server, found.given, found.folder)
        ) as steps:
            async for event, data in steps:
                if event == "done":  # a save's "needs a sign-in" is out of date now
                    issues = family_issues.of(scope, name)
                    data = {**data, "issues": [i.dump() for i in issues]}
                yield event, data

    # Step 1 of a sign-in (all the steps are listed in `runtime/mcp/signin.py`)
    return sse_response(events())


@router.post(SERVER + "/sign-in/callback", status_code=204)
async def paste_callback(
    name: Name,
    agent_id: ItemId,
    mcp_id: ItemId,
    pasted: Pasted,
) -> Response:
    """Give a sign-in going on the address the browser ended at, for when it could not reach
    Protean (which runs on another machine)."""
    scope = current(name)
    found = entry.find(scope, name, agent_id, mcp_id)
    signin.paste(entry.sign_in_target(scope, name, agent_id, found).key, pasted.url)
    return Response(status_code=204)


@router.delete(SERVER + "/sign-in", response_model=oauth.SignInStatus)
async def sign_out(name: Name, agent_id: ItemId, mcp_id: ItemId) -> oauth.SignInStatus:
    """Sign out: the server is told to forget the tokens where it can be, and they are deleted.
    Answers with where the sign-in stands now."""
    scope = current(name)
    found = entry.find(scope, name, agent_id, mcp_id)
    target = entry.sign_in_target(scope, name, agent_id, found)
    if signin.going(target.key):
        raise AppError(409, BUSY, "A sign-in to this server is going on.")
    await oauth.sign_out(target)
    now = oauth.status(target)
    return oauth.SignInStatus(state=now["state"], scope=now["scope"])


# ---- tools and folders


@router.get("/agents/{agent_id}/tools", response_model=BuiltIns)
async def agent_tools(name: Name, agent_id: ItemId) -> BuiltIns:
    """The tools Protean itself gives the agent, as the family is now. Those of its MCP servers are
    listed one server at a time."""
    scope = current(name)
    doc = read_json(entry.folder_of(scope, name) / "family.json") or {}
    agent = next((a for a in agent_dicts(doc) if a.get("id") == agent_id), None)
    if agent is None:
        raise AppError(404, NOT_FOUND, f"The family has no agent “{agent_id}”.")
    cfg = settings_store.read(scope, name, agent_id)
    skills = bool(agent.get("skills"))
    info = agent_info.resolve(agent_id, cfg, has_skills=skills)
    sees = frozenset()
    connected = {c.id for c in connections_store.connections()}
    if info.connection_id in connected and info.model:
        sees = takes(connections_store.get(info.connection_id), info.model)
    found = builtin_tools.possible(
        sub_agents=bool(agent.get("sub-agents")),
        shell=agent_info.bash_on(cfg, has_skills=skills),
        root=(doc.get("agents") or {}).get("id") == agent_id,
        takes=sees,
    )
    tools = [
        BuiltIn(
            name=tool["name"],
            description=tool["description"],
            params=[
                BuiltInParam(**p.model_dump(), conditional=p.name in some)
                for p in params_of(tool["input_schema"])
            ],
            conditional=only_some,
        )
        for tool, only_some, some in found
    ]
    marked = any(t.conditional or any(p.conditional for p in t.params) for t in tools)
    return BuiltIns(tools=tools, note=builtin_tools.CONDITIONAL if marked else None)


@router.post(SERVER + "/tools", response_model=Tools)
async def list_tools(name: Name, agent_id: ItemId, mcp_id: ItemId) -> Tools:
    """Connect to an MCP server and list its tools, with what each one takes. A server Protean
    starts is started, in its folder and with its values, as it would run; then it is stopped.
    Tools are listed, never called. Nothing is stored: the lists are the server's, and vary by
    account. 422 `mcp_failed` (with the reason) when it cannot be reached."""
    from protean.runtime.mcp import client as mcp

    scope = current(name)
    found = entry.find(scope, name, agent_id, mcp_id)
    more: list[str] = []
    try:
        probed = await readiness.reach(
            scope, found.folder, name, agent_id, found.server, found.given, more
        )
    except Failure as failed:
        raise AppError(
            422, MCP_FAILED, readiness.masker(found.secrets, more)(failed.message)
        ) from None
    except (
        Exception
    ) as exc:  # the answer to the person is the reason, not a stack trace
        log.exception(
            "Listing the tools of %s of %s failed unexpectedly", mcp_id, agent_id
        )
        message = f"It could not be reached: {type(exc).__name__}: {exc}"
        raise AppError(
            422, MCP_FAILED, readiness.masker(found.secrets, more)(message)
        ) from None
    assert isinstance(probed, mcp.Probed)
    return Tools(
        server=probed.server,
        tools=[
            Tool(name=t.name, description=t.description, params=params_of(t.schema))
            for t in probed.described
        ],
    )


@router.post("/reveal", status_code=204)
async def reveal(name: Name, req: RevealRequest) -> Response:
    """Open the folder in the system file manager."""
    folders.open_folder(
        folders.folder(current(name), name, req.kind, req.agent_id, req.item_id)
    )
    return Response(status_code=204)
