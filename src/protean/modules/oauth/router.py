from typing import Literal

from fastapi import APIRouter, Response
from fastapi.responses import StreamingResponse

from protean.core.errors import BUSY, AppError
from protean.core.patterns import ItemId, Name
from protean.core.sse import sse_response
from protean.modules.oauth import entry
from protean.modules.oauth.schemas import Pasted, SignInStatus
from protean.runtime import oauth, signin

router = APIRouter(prefix="/oauth", tags=["oauth"])
Scope = Literal["draft", "family"]
WHERE = "/{scope}/{name}/{agent_id}/{mcp_id}"


@router.get(WHERE, response_model=SignInStatus)
async def get_status(
    scope: Scope, name: Name, agent_id: ItemId, mcp_id: ItemId
) -> dict:
    """Where the sign-in to this server stands. Nothing is asked of the server."""
    return oauth.status(entry.find(scope, name, agent_id, mcp_id).target)


@router.post(WHERE + "/sign-in")
async def sign_in(
    scope: Scope, name: Name, agent_id: ItemId, mcp_id: ItemId
) -> StreamingResponse:
    """Sign in to the server, streaming the progress.

    Events: `url` ({authorizationUrl, scope, server, redirectUri}: the person is to open it), then
    one `done` ({state, scope, expiresAt, tools}) or one `error` (`sign_in_failed`, or `busy` when
    the server is already being signed in to). The stream is the sign-in: closing it ends it.
    """
    found = entry.find(scope, name, agent_id, mcp_id)
    # Step 1 of a sign-in (all the steps are listed in `runtime/signin.py`)
    return sse_response(
        signin.sign_in(found.target, found.server, found.given, found.folder)
    )


@router.post(WHERE + "/callback", status_code=204)
async def paste_callback(
    scope: Scope, name: Name, agent_id: ItemId, mcp_id: ItemId, pasted: Pasted
) -> Response:
    """Give a sign-in going on the address the browser ended at, for when it could not reach
    Protean (which runs on another machine)."""
    signin.paste(entry.find(scope, name, agent_id, mcp_id).target.key, pasted.url)
    return Response(status_code=204)


@router.delete(WHERE, status_code=204)
async def sign_out(
    scope: Scope, name: Name, agent_id: ItemId, mcp_id: ItemId
) -> Response:
    """Sign out: the server is told to forget the tokens where it can be, and they are deleted."""
    found = entry.find(scope, name, agent_id, mcp_id)
    if signin.going(found.target.key):
        raise AppError(409, BUSY, "A sign-in to this server is going on.")
    await oauth.sign_out(found.target)
    return Response(status_code=204)
