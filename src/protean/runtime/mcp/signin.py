"""Signing in to an MCP server: a person opens a page in the browser, and the sign-in server sends
the browser back to an address on this machine, where Protean listens.

A sign-in is a stream of events, like a save:

    url    where to send the person: {authorizationUrl, scope, server, redirectUri}
    done   it worked: {state, scope, expiresAt, tools}
    error  it did not (the code `sign_in_failed`, with what to tell the person), or `busy` when this
           server is already being signed in to

The person opens the address (the page's own button: a browser only opens a window a person asked
for), signs in on the server's page, and the browser lands on `http://localhost:PORT/callback`, which
the listener here answers. When the browser cannot reach this machine (Protean runs on another one),
the person pastes the address it ended at (`paste`), as Claude Code asks them to.

The connection is made with the entry's own auth, in a task whose context says a person is here: that
is what lets the browser step happen at all (see `oauth._redirect`). A closed stream ends it.

The steps of a sign-in (the comments in the code say "Step N" for these numbers):

    UI                 Backend            MCP server         OAuth server       Browser
    |                  |                  |                  |                  |
 1  |--- sign-in ----->|                  |                  |                  |
 2  |                  |- listen 127.0.0.1|                  |                  |
 3  |                  |-- no token ----->|                  |                  |
 4  |                  |<-- 401 + URL ----|                  |                  |
 5  |                  |- GET metadata -->|                  |                  |
    |                  |<-- OAuth server -|                  |                  |
 6  |                  |-- GET metadata -------------------->|                  |
    |                  |<-- endpoints, PKCE S256 ------------|                  |
 7  |                  |-- register client ----------------->|                  |
    |                  |<-- client_id ----------------------|                  |
 8  |                  |- PKCE, state, authorization URL
 9  |<--- url event ---|                  |                  |                  |
10  |- click "Open the sign-in page" ------------------------------------------>|
11  |                  |                  |                  |<- GET auth URL --|
    |                  |                  |                  |  you are logged in (cookie), click Allow
12  |                  |                  |                  |-- redirect ----->|
13  |                  |<-- GET localhost:PORT/callback?code,state,iss ---------|
    |                  |- check state, iss
14  |                  |-- POST code + verifier ------------>|                  |
    |                  |<-- access + refresh tokens ---------|                  |
15  |                  |- keep tokens (keys folder)
16  |                  |- Bearer, tools ->|                  |                  |
    |                  |<-- N tools ------|                  |                  |
17  |<--- done --------|                  |                  |                  |

later, no browser:
R1  |                  |-- POST refresh token -------------->|   (token ended or rejected)
    |                  |<-- new access + refresh tokens -----|
R2  |                  |-- revoke token -------------------->|   (Sign out), then the file is deleted

Step 6 reads the metadata at `oauth.authServerMetadataUrl` when the entry gives one (`oauth.metadata_at`).
The entry's headers (not `Authorization`) go along on what is asked of the MCP server's own address
in steps 3-7 and 14 (`oauth.request_guard`), for a server behind a proxy that wants one; never to
another address. Step 7 is skipped when a client is already saved or the entry gives a `clientId`; with a client
metadata document the document's URL is the client_id and there is no registration call. Step 8
also picks the scope: the entry's pinned `scopes`, else what the 401 asked for. R1 is
`oauth._renew` (and the SDK, when a token has ended); R2 is `oauth.sign_out`.

Note: Actual OAuth Flow starts from Step 12.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from pydantic import AnyUrl

from protean import config
from protean.core import loopback
from protean.core.errors import (
    BUSY,
    INVALID_REQUEST,
    NOT_FOUND,
    SIGN_IN_FAILED,
    AppError,
)
from protean.core.sse import Event
from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime.environment import child_env
from protean.runtime.mcp import headers as headers_of
from protean.runtime.mcp import oauth
from protean.runtime.mcp.failure import Failure

log = logging.getLogger(__name__)

_open: dict[oauth.Key, oauth.Session] = {}  # the sign-ins being done now


def going(key: oauth.Key) -> bool:
    """Whether the server is being signed in to now."""
    return key in _open


def paste(key: oauth.Key, text: str) -> None:
    """The address the person's browser ended at, pasted, for when it could not reach Protean
    (step 13, by hand instead of through the listener)."""
    session = _open.get(key)
    if session is None:
        raise AppError(404, NOT_FOUND, "No sign-in is going on for this server.")
    parts = urlsplit(text.strip())
    params = dict(parse_qsl(parts.query))
    if parts.path != config.OAUTH_CALLBACK_PATH or not (
        {"code", "error"} & params.keys()
    ):
        raise AppError(
            422,
            INVALID_REQUEST,
            f"That is not the address the browser ended at: it looks like "
            f"http://localhost:PORT{config.OAUTH_CALLBACK_PATH}?code=…",
        )
    session.deliver(params)


async def _connect(
    t: oauth.Target,
    server: McpEntry,
    given: values.McpValues,
    folder: Path,
    headers: dict[str, str],
    session: oauth.Session,
) -> dict:
    from protean.runtime.mcp import client as mcp

    env = {
        n: given.server_env[n] for n in server.server_env or [] if n in given.server_env
    }
    server = mcp.started(server, env)
    t = replace(
        t, url=server.url or t.url
    )  # a local server's address is known only now
    token = oauth.doing(session)  # the browser step finds the person through this
    try:
        provider = oauth.shared(t)
        # Steps 3-8 and 14-16 happen inside this connection, driven by the SDK with this provider
        provider.context.client_metadata.redirect_uris = [AnyUrl(session.redirect_uri)]
        probed = await mcp.sign_in(server, folder, child_env(env), headers, provider)
    finally:
        oauth.done(token)
    return {**oauth.status(t), "tools": len(probed.tools or [])}


async def sign_in(
    t: oauth.Target, server: McpEntry, given: values.McpValues, folder: Path
) -> AsyncGenerator[Event]:
    """Sign in to the server of `server` (see the module doc). `folder` is where its commands run:
    the draft's or the family's own."""
    if t.key in _open:
        raise AppError(409, BUSY, "This server is already being signed in to.")
    # Step 1 arrived (the route opened this stream).
    headers = await _headers(server, given, folder)
    if headers_of.has_authorization(headers):
        raise AppError(
            422,
            SIGN_IN_FAILED,
            "This server sends its own Authorization header, so it does not use a sign-in.",
        )
    session = oauth.Session(redirect_uri="")
    # Step 2: listen on 127.0.0.1 for the browser coming back (step 13)
    listener, port = await _listen_for(t, session)
    session.redirect_uri = f"http://localhost:{port}{config.OAUTH_CALLBACK_PATH}"
    _open[t.key] = session
    # Steps 3-8 and 14-16 run in this task (`_connect`); it tells us what to pass on (step 9)
    work = asyncio.create_task(_connect(t, server, given, folder, headers, session))
    try:
        while True:
            told = asyncio.create_task(session.told.get())
            await asyncio.wait({work, told}, return_when=asyncio.FIRST_COMPLETED)
            if told.done():
                yield told.result()  # Step 9: the `url` event, to the UI
                continue
            told.cancel()
            break
        while not session.told.empty():
            yield session.told.get_nowait()
        try:
            yield "done", await work  # Step 17: connected and signed in
        except Failure as failed:
            raise AppError(422, SIGN_IN_FAILED, failed.message) from None
        except oauth.SignInError as wrong:
            raise AppError(422, SIGN_IN_FAILED, str(wrong)) from None
    finally:
        work.cancel()
        listener.close()
        _open.pop(t.key, None)
        await asyncio.gather(work, listener.wait_closed(), return_exceptions=True)


def _registered_port(t: oauth.Target) -> int | None:
    """The port of the address this server registered the client with, if it did. Servers that
    compare the address exactly want the same one again: a random port would not match."""
    saved = oauth.read(t) or {}
    for address in (saved.get("client") or {}).get("redirect_uris") or []:
        parts = urlsplit(address)
        if parts.hostname in oauth.LOOPBACK:
            return parts.port
    return None


async def _listen_for(
    t: oauth.Target, session: oauth.Session
) -> tuple[asyncio.Server, int]:
    """Listen at the port the entry fixes, else the one the client was registered with if it is
    free, else any."""
    if t.oauth.callback_port:
        return await loopback.listen(
            config.OAUTH_CALLBACK_PATH, t.oauth.callback_port, session.deliver
        )
    if port := _registered_port(t):
        try:
            return await loopback.listen(
                config.OAUTH_CALLBACK_PATH, port, session.deliver
            )
        except AppError:
            pass  # taken now: a server that wants this one will say so
    return await loopback.listen(config.OAUTH_CALLBACK_PATH, None, session.deliver)


async def _headers(
    server: McpEntry, given: values.McpValues, folder: Path
) -> dict[str, str]:
    try:
        return await headers_of.assemble(server, given, folder)
    except Failure as failed:
        raise AppError(422, SIGN_IN_FAILED, failed.message) from None
