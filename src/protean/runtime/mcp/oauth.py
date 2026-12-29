"""Signing in to MCP servers (OAuth): what a sign-in leaves, and the auth that uses it.

The MCP SDK speaks the protocol (discovery, registration, PKCE, tokens, refresh, step-up). This
module is what it leaves to the application:

- **Where a sign-in is kept**: the `oauth` key of `keys/<drafts|families>/<family>/mcps/<agent>/<mcp-id>.json`,
  the file `values` keeps the entry's header and environment values in. `oauth.clientSecret` in it
  is the person's (`values` writes it; this module keeps it when it writes, and sign-out leaves it);
  the rest is the sign-in, which `values` never returns and keeps when it writes. Owner-only: the address it was made for, the tokens and when
  they end, the client the server registered, and the server's metadata. The SDK forgets the last
  two when Protean restarts, and without them it would try to refresh at `<server>/token`.
- **One auth per entry**, shared by every connection to it, so that two connections never refresh
  one rotating refresh token at once.
- **The gate**: the browser step is done only inside a sign-in session a person started
  (`signin.py`). Anywhere else (a save, a job, a run) it raises `NeedsSignIn` at once, naming the
  scope, and never waits.
- **What the SDK does not check**: that the server supports PKCE, where its requests may go, what a
  sign-in address may be, which scopes are asked for (it falls back to every scope the server has),
  and revocation at sign-out.

The steps of a sign-in are listed in `signin.py`; the comments here say which step each part is.

The SDK is imported only when it is needed, as it is half a second of startup.
"""

import asyncio
import ipaddress
import logging
import socket
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import AnyUrl, ValidationError

from protean import config
from protean.core.errors import AppError
from protean.core.schemas import CamelModel
from protean.core.sse import Event
from protean.core.storage import read_json, write_json_atomic
from protean.family import values
from protean.family.folder import agent_dicts
from protean.family.schemas import McpEntry, McpOAuth, local_url

if TYPE_CHECKING:
    import httpx2

    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import (
        AuthorizationCodeResult,
        OAuthClientInformationFull,
        OAuthMetadata,
        OAuthToken,
    )

log = logging.getLogger(__name__)

Key = tuple[values.Scope, str, str, str]  # scope, family name, agent id, MCP id
LOOPBACK = ("localhost", "127.0.0.1", "::1")


class NeedsSignIn(Exception):
    """A server wants a sign-in, or a new one, and nobody is here to do it."""

    def __init__(self, scope: str | None, again: bool) -> None:
        asks = f" It asks for: {scope}." if scope else ""
        if again:
            super().__init__(f"The sign-in is no longer enough: sign in again.{asks}")
        else:
            super().__init__(f"This server needs a sign-in.{asks}")
        self.scope = scope


class Renewed(Exception):
    """The server rejected the token, and a new one was got with the refresh token: the connection
    is to be made again (once)."""


class SignInError(Exception):
    """A sign-in that cannot go on, with what to tell the person."""


class Blocked(Exception):
    """A request that Protean will not make while signing in to a server, and why."""


@dataclass(frozen=True)
class Target:
    """One http MCP server entry that can be signed in to: where its sign-in is kept, and what the
    entry says about signing in."""

    key: Key
    url: str  # where the requests go
    oauth: McpOAuth
    client_secret: str | None = None
    kept_for: str = ""  # the address its sign-in is kept for, when it is not `url`


def target(
    scope: values.Scope,
    name: str,
    agent_id: str,
    server: McpEntry,
    given: values.McpValues,
) -> Target | None:
    """The target of `server`, or None for one that has no address (a stdio server). A server
    Protean starts has its `url` only once it is started; its sign-in is kept for what does not
    change from one start to the next (see `local_url`)."""
    if server.managed_by == "harness":
        if server.transport != "http":
            return None
        kept = local_url(server.port, server.path)
    elif server.url:
        kept = server.url
    else:
        return None
    oauth = server.oauth or McpOAuth()
    return Target(
        (scope, name, agent_id, server.id),
        server.url or kept,
        oauth,
        given.oauth_client_secret if oauth.client_id else None,
        kept,
    )


@dataclass
class Session:
    """A sign-in a person is doing now. The browser step tells them what to open through `told`, and
    waits for `answer`: the parameters the browser came back with."""

    redirect_uri: str
    told: asyncio.Queue[Event] = field(default_factory=asyncio.Queue)
    answer: asyncio.Future[dict[str, str]] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )

    def deliver(self, params: dict[str, str]) -> None:
        """The browser came back (or the person pasted where it ended up): the first answer counts."""
        if not self.answer.done():
            self.answer.set_result(params)


_session: ContextVar[Session | None] = ContextVar("signin_session", default=None)
_headers: ContextVar[dict[str, str] | None] = ContextVar(
    "signin_headers", default=None
)  # the entry's headers, while a connection to it is being made


def doing(session: Session | None) -> Any:
    """Set the session of the current task, for the browser step to find. Returns the token that
    `done` takes."""
    return _session.set(session)


def done(token: Any) -> None:
    _session.reset(token)


def sending(headers: dict[str, str]) -> Any:
    """Set the headers of the entry for the requests of the current task (`request_guard` adds them
    to the ones that go to the server's own address). Returns the token that `stop_sending` takes."""
    return _headers.set(headers)


def stop_sending(token: Any) -> None:
    _headers.reset(token)


def find[E: BaseException](
    error: BaseException, kind: type[E] | tuple[type[E], ...]
) -> E | None:
    """The first error of `kind` in `error`, looking inside groups of errors and at what caused it."""
    seen: set[int] = set()
    stack = [error]
    while stack:
        found = stack.pop()
        if id(found) in seen:
            continue
        seen.add(id(found))
        if isinstance(found, kind):
            return found
        if isinstance(found, BaseExceptionGroup):
            stack.extend(found.exceptions)
        stack.extend(e for e in (found.__cause__, found.__context__) if e is not None)
    return None


# ---- the file ---------------------------------------------------------------------------------------------


def path(key: Key) -> Path:
    scope, name, agent_id, mcp_id = key
    return values.folder(scope, name) / "mcps" / agent_id / f"{mcp_id}.json"


def _whole(key: Key) -> dict:
    """The whole file of the entry (its values too), or {} if there is none or it is not JSON (the
    next write replaces it). To change it: read it here, change it, write it, with no `await` in
    between, so that `values.write` cannot slip a write in."""
    try:
        return read_json(path(key)) or {}
    except AppError:
        return {}


def _load(key: Key) -> dict | None:
    """The sign-in the file keeps (not the client secret the person gave, which is in the same
    `oauth` key), or None when there is none."""
    block = _whole(key).get(values.SIGN_IN)
    if not isinstance(block, dict):
        return None
    return {k: v for k, v in block.items() if k != values.CLIENT_SECRET} or None


def _secret_in(whole: dict) -> dict[str, str]:
    """The client secret of the `oauth` key, as the part of it that is not the sign-in's."""
    block = whole.get(values.SIGN_IN)
    secret = block.get(values.CLIENT_SECRET) if isinstance(block, dict) else None
    return {values.CLIENT_SECRET: secret} if secret else {}


def _drop(key: Key) -> None:
    """Delete a sign-in: its key, and the file if nothing else is in it, and then the folders that
    leaves empty (the agent's, `mcps/`, and the family's own keys folder), as `values` does when it
    removes the last value file."""
    file = path(key)
    whole = _whole(key)
    had = _load(key) is not None
    if secret := _secret_in(
        whole
    ):  # the person's client secret stays: it is not a sign-in
        whole[values.SIGN_IN] = secret
    else:
        whole.pop(values.SIGN_IN, None)
    if whole:  # the values of the entry stay
        if had:
            write_json_atomic(file, whole)
        return
    file.unlink(missing_ok=True)
    stop = values.folder(key[0], key[1]).parent  # keys/drafts or keys/families stays
    for folder in file.parents:
        if folder == stop:
            break
        try:
            folder.rmdir()
        except OSError:
            break  # not empty (or gone): the folders above it are not empty either


def read(t: Target) -> dict | None:
    """What the sign-in of `t` left, or None when it has none: a sign-in made for another address
    does not count, and is removed."""
    saved = _load(t.key)
    if saved is not None and saved.get("url") != (t.kept_for or t.url):
        _drop(t.key)
        saved = None
    return saved


def _write(t: Target, saved: dict) -> None:
    whole = _whole(t.key)
    block = {**_secret_in(whole), **saved, "url": t.kept_for or t.url}
    write_json_atomic(path(t.key), {**whole, values.SIGN_IN: block})


class Store:
    """Where the SDK keeps what it learns about one server: the tokens and the client registered with
    it (the SDK's `TokenStorage`). A client the person gave (`oauth.clientId`) is not stored here: it
    is the entry's."""

    def __init__(self, t: Target) -> None:
        self.t = t
        self.context: Any = None  # the SDK's context, set when the provider is made

    async def get_tokens(self) -> OAuthToken | None:
        from mcp.shared.auth import OAuthToken

        saved = read(self.t)
        tokens = saved.get("tokens") if saved else None
        return OAuthToken.model_validate(tokens) if tokens else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        # Step 15 (and R1: every renewal keeps the new tokens here too)
        saved = read(self.t) or {}
        saved["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        saved["expiresAt"] = self.context.token_expiry_time if self.context else None
        meta = self.context.oauth_metadata if self.context else None
        if meta is not None:  # what a restart needs to refresh at the right address
            saved["metadata"] = meta.model_dump(mode="json", exclude_none=True)
        _write(self.t, saved)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        from mcp.shared.auth import OAuthClientInformationFull

        if self.t.oauth.client_id:  # registered by the person: the entry says who it is
            secret = self.t.client_secret
            return OAuthClientInformationFull(
                client_id=self.t.oauth.client_id,
                client_secret=secret,
                token_endpoint_auth_method=self._auth_method(secret),
            )
        saved = read(self.t)
        client = saved.get("client") if saved else None
        return OAuthClientInformationFull.model_validate(client) if client else None

    def _auth_method(self, secret: str | None) -> str:
        if not secret:
            return "none"
        saved = read(self.t) or {}
        offered = (saved.get("metadata") or {}).get(
            "token_endpoint_auth_methods_supported"
        )
        if (
            offered
            and "client_secret_post" not in offered
            and "client_secret_basic" in offered
        ):
            return "client_secret_basic"
        return "client_secret_post"

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        # the client_id step 7 got, kept so that the next sign-in does not register again
        saved = read(self.t) or {}
        saved["client"] = client_info.model_dump(mode="json", exclude_none=True)
        _write(self.t, saved)


def status(t: Target) -> dict:
    """The sign-in of `t` as the editor shows it, from the file alone (nothing is asked of the
    server): `signed-out`, `signed-in` (its token works, or can be renewed) or `expired`."""
    saved = read(t) or {}
    tokens = saved.get("tokens")
    if not tokens:
        return {"state": "signed-out", "scope": None, "expiresAt": None}
    ends = saved.get("expiresAt")
    refreshable = bool(tokens.get("refresh_token"))
    over = ends is not None and time.time() > ends
    return {
        "state": "expired" if over and not refreshable else "signed-in",
        "scope": tokens.get("scope"),
        "expiresAt": ends,
    }


class SignInStatus(CamelModel):
    """Where the sign-in to an MCP server stands, as the editor shows it: `signed-out`, `signed-in`
    (its token works, or can be renewed) or `expired` (it cannot)."""

    state: Literal["signed-out", "signed-in", "expired"]
    scope: str | None = None


def statuses(
    scope: values.Scope, name: str, family: dict
) -> dict[str, dict[str, SignInStatus]]:
    """The sign-in of every server of the family that can be signed in to, by agent and server id.
    Nothing is asked of the servers. An entry that is not set up yet has none."""
    stored = values.read(scope, name).mcps
    found: dict[str, dict[str, SignInStatus]] = {}
    for agent in agent_dicts(family):
        agent_id = agent.get("id")
        if not isinstance(agent_id, str):
            continue
        for raw in agent.get("mcps") or []:
            try:
                server = McpEntry.model_validate(raw)
            except ValidationError:
                continue
            given = stored.get(agent_id, {}).get(server.id, values.McpValues())
            entry = target(scope, name, agent_id, server, given)
            if entry is not None:
                saved = status(entry)
                found.setdefault(agent_id, {})[server.id] = SignInStatus(
                    state=saved["state"], scope=saved["scope"]
                )
    return found


def secrets_of(t: Target) -> list[str]:
    """The tokens and the client secret of `t`, so that no message can show them."""
    saved = read(t) or {}
    tokens = saved.get("tokens") or {}
    found = [tokens.get("access_token"), tokens.get("refresh_token"), t.client_secret]
    return [s for s in found if s and len(s) >= 4]


# ---- where requests may go ----------------------------------------------------------------------------


def _local(host: str) -> bool:
    """Whether `host` is on this machine or its network: a name or an address that is not public."""
    if host in LOOPBACK:
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    try:
        found = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False  # it will not resolve for the request either, which says so
    return any(not ipaddress.ip_address(f[4][0]).is_global for f in found)


def request_guard(server_url: str) -> Any:
    """A function for httpx2's request hook: what a sign-in may ask of the network. Every address,
    the server's own too, must be https (one on this machine may be plain http), and unless the server is itself on this
    machine or its network, no address may be one of its own network: a server that says its
    sign-in is at 169.254.169.254 or at localhost is not to be believed.

    What the SDK builds itself (the metadata lookups, registering, the token) carries none of the
    entry's headers, as a request made by the client would. A server behind a proxy that wants a
    header of its own needs it on those too, so the headers set by `sending` are added to the
    requests that go to the server's own address (steps 3-7 and 14 when the sign-in server is
    there too, R1). Never to another address: a key in a header is not for a third party. And never
    `Authorization`, which is the token's."""
    own = urlsplit(server_url)
    inside: list[
        bool
    ] = []  # whether the server itself is inside: decided once, on the first request

    async def check(request: httpx2.Request) -> None:
        # runs before every request of steps 3-7 and 14, and of R1 and R2
        url = request.url
        if url.scheme != "https" and url.host not in LOOPBACK:
            raise Blocked(
                f"A sign-in is only done over https, and {url.host} is plain http."
            )
        if (url.scheme, url.host, url.port) == (own.scheme, own.hostname, own.port):
            for name, value in (_headers.get() or {}).items():
                if name.lower() != "authorization" and name not in request.headers:
                    request.headers[name] = value
            return
        if not inside:
            inside.append(await asyncio.to_thread(_local, own.hostname or ""))
        if not inside[0] and await asyncio.to_thread(_local, url.host):
            raise Blocked(
                f"The server sent Protean to {url.host}, which is on this machine's network."
            )

    return check


# ---- the auth of an entry -------------------------------------------------------------------------------

_providers: dict[Key, tuple[tuple[Target, str | None], OAuthClientProvider]] = {}


def _check_url(url: str) -> None:
    """The address a person is sent to must be one a browser may open: https, or http on this
    machine, with nothing else in it (no javascript:, data: or file:, no control characters)."""
    parts = urlsplit(url)
    plain = parts.scheme == "http" and parts.hostname in LOOPBACK
    if (parts.scheme != "https" and not plain) or not parts.hostname:
        raise SignInError("The sign-in server gave an address that is not https.")
    if any(ord(c) < 32 or c == "\x7f" for c in url) or len(url) > 4096:
        raise SignInError("The sign-in server gave an address Protean will not open.")


_challenged: dict[
    str, str | None
] = {}  # server address -> the scope its last 401 or 403 asked for


METADATA_PATHS = (
    "/.well-known/oauth-authorization-server",
    "/.well-known/openid-configuration",
)


def metadata_at(address: str | None) -> Any:
    """A function for httpx2's request hook (step 6): the SDK reads the sign-in server's metadata
    at the addresses the specs name, which it works out itself and cannot be told otherwise. When
    the entry gives an address (`oauth.authServerMetadataUrl`), those lookups are sent there
    instead; the first that answers is taken, and the SDK checks the document as it does any other
    (its `issuer` must be the one the server named). Run before `request_guard`, so the address
    given is checked as any other."""
    import httpx2

    async def look(request: httpx2.Request) -> None:
        if (
            address
            and request.method == "GET"
            and any(p in request.url.path for p in METADATA_PATHS)
        ):
            request.url = httpx2.URL(address)
            request.headers["host"] = request.url.netloc.decode("ascii")

    return look


def response_watch(server_url: str) -> Any:
    """A function for httpx2's response hook: remember what scope the server's last refusal asked
    for. The SDK picks a scope from it, from the server's metadata, or from every scope the sign-in
    server has; the last is not asked for, and only the first two are known to be what the server
    wants."""
    from mcp.client.auth.utils import extract_field_from_www_auth

    async def watch(response: httpx2.Response) -> None:
        # step 4: the 401 says which scope the server wants
        if response.status_code in (401, 403):
            _challenged[server_url] = extract_field_from_www_auth(response, "scope")

    return watch


def _scope_to_ask(
    asked: str | None,
    pinned: str | None,
    from_server: bool,
    server: OAuthMetadata | None,
    documented: bool = False,
) -> str | None:
    """The scopes to ask for, as Claude Code does: the ones the entry pins, else what the server
    asked for (`asked` is the SDK's choice, which also holds what was granted before, for a
    step-up). Without either, none: the server's own defaults. When the entry gives the address of
    the sign-in server's metadata (`documented`), the scopes that document lists are asked for
    unless some are pinned: Claude Code does the same."""
    if pinned:
        scopes = pinned.split()
        offered = server.scopes_supported or [] if server else []
        if "offline_access" in offered and "offline_access" not in scopes:
            scopes.append("offline_access")  # so that the token can be renewed
        return " ".join(scopes)
    if documented and server and server.scopes_supported:
        return " ".join(server.scopes_supported)
    return asked if from_server else None


def _with_scope(url: str, scope: str | None) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("scope", "prompt")]
    if scope:
        query.append(("scope", scope))
        if "offline_access" in scope.split():
            query.append(("prompt", "consent"))  # what OpenID Connect asks for it
    return parts._replace(query=urlencode(query)).geturl()


async def _renew(t: Target, provider: OAuthClientProvider) -> bool:
    """R1: renew the sign-in with its refresh token, when the server rejected a token that Protean's
    clock still thought good (the SDK renews only the ones it knows to have ended). True when it
    worked; False when the server no longer takes the refresh token, which is then forgotten."""
    import httpx2

    from mcp.shared.auth import OAuthToken

    context = provider.context
    tokens, client, server = (
        context.current_tokens,
        context.client_info,
        context.oauth_metadata,
    )
    if not (tokens and tokens.refresh_token and client and server):
        return False
    data = {
        "grant_type": "refresh_token",
        "refresh_token": tokens.refresh_token,
        "client_id": client.client_id,
        "resource": context.get_resource_url(),
    }
    data, headers = context.prepare_token_auth(
        data, {"Content-Type": "application/x-www-form-urlencoded"}
    )
    guard = request_guard(context.server_url)
    async with httpx2.AsyncClient(timeout=10, event_hooks={"request": [guard]}) as http:
        answer = await http.post(str(server.token_endpoint), data=data, headers=headers)
    if answer.status_code in (400, 401):
        context.clear_tokens()
        saved = read(t) or {}
        saved.pop("tokens", None)
        saved.pop("expiresAt", None)
        _write(t, saved)
        return False
    if answer.status_code != 200:
        raise SignInError(
            f"The sign-in server answered {answer.status_code} when the sign-in was renewed."
        )
    renewed = OAuthToken.model_validate_json(answer.content)
    renewed.scope = renewed.scope or tokens.scope
    renewed.refresh_token = renewed.refresh_token or tokens.refresh_token
    context.current_tokens = renewed
    context.update_token_expiry(renewed)
    await context.storage.set_tokens(renewed)
    return True


async def _redirect(t: Target, provider: OAuthClientProvider, url: str) -> None:
    """The browser step, as the SDK reaches it, after steps 3-7 (the 401, the metadata, the client):
    step 8 is checked and finished here (scope, PKCE, the address), and step 9 is told to the UI.
    With no person here (a save, a run) it ends in `NeedsSignIn`; with a token that the server
    rejected it is R1 instead (`_renew`) and there is no browser."""
    context = provider.context
    resource, server = context.protected_resource_metadata, context.oauth_metadata
    asked = dict(parse_qsl(urlsplit(url).query)).get("scope")
    challenge = set((_challenged.get(t.url) or "").split())
    from_server = bool(challenge or (resource and resource.scopes_supported))
    pinned = set((t.oauth.scopes or "").split())
    granted = set()
    if context.current_tokens:
        granted = set((context.current_tokens.scope or "").split())
    if pinned and (leftout := challenge - granted - pinned):
        raise SignInError(
            f"The server asks for {' '.join(sorted(leftout))}, which oauth.scopes leaves out: "
            "add it there, then sign in again."
        )
    asks = pinned | challenge or set(
        (resource.scopes_supported or []) if resource else []
    )
    # a token the server rejected is renewed before a person is asked, unless more scope is wanted
    if (
        context.current_tokens
        and not (asks - {"offline_access"} - granted)
        and await _renew(t, provider)
    ):
        raise Renewed
    scope = _scope_to_ask(
        asked,
        t.oauth.scopes,
        from_server,
        server,
        bool(t.oauth.auth_server_metadata_url),
    )
    session = _session.get()
    if session is None:
        raise NeedsSignIn(scope, again=bool(context.current_tokens))
    _check_url(url)
    if server is None:
        raise SignInError(
            "The sign-in server publishes no metadata, so Protean cannot tell that it supports PKCE."
        )
    if "S256" not in (server.code_challenge_methods_supported or []):
        raise SignInError(
            "The sign-in server does not say that it supports PKCE (S256), which MCP requires."
        )
    context.client_metadata.scope = scope
    url = _with_scope(url, scope)
    session.answer = (
        asyncio.get_running_loop().create_future()
    )  # a new answer for each round
    session.told.put_nowait(  # Step 9: `signin.sign_in` sends this to the UI
        (
            "url",
            {
                "authorizationUrl": url,
                "scope": scope,
                "server": urlsplit(url).netloc,
                "redirectUri": session.redirect_uri,
            },
        )
    )


async def _callback(provider: OAuthClientProvider) -> AuthorizationCodeResult:
    """The other half of the browser step: waits for step 13 (what the browser came back with, put
    here by the listener or by a paste) and checks it. The SDK then does step 14 with the code."""
    from mcp.client.auth.utils import issuers_match
    from mcp.shared.auth import AuthorizationCodeResult

    session = _session.get()
    assert session is not None  # `_redirect` raised first when there is none
    params = await session.answer
    server = provider.context.oauth_metadata
    issuer = params.get("iss")
    if "error" in params:
        if issuer and server and not issuers_match(issuer, str(server.issuer)):
            raise SignInError("The answer did not come from the server that was asked.")
        why = params.get("error_description") or params["error"]
        raise SignInError(f"The sign-in server refused: {why}")
    if not params.get("code"):
        raise SignInError("The browser came back without a code.")
    return AuthorizationCodeResult(
        code=params["code"], state=params.get("state"), iss=issuer
    )


def shared(t: Target) -> OAuthClientProvider:
    """The auth of `t`: one for each entry, shared by every connection to it. It is made again when
    the entry changes."""
    have = _providers.get(t.key)
    if have and have[0] == (t, config.CLIENT_METADATA_URL):
        return have[1]
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import (
        OAuthClientMetadata,
        OAuthMetadata,
    )

    store = Store(t)

    async def redirect(url: str) -> None:
        await _redirect(t, provider, url)

    async def callback() -> AuthorizationCodeResult:
        return await _callback(provider)

    # The SDK does steps 4-7 and 14 with this provider: what to register (step 7: the client
    # metadata below, or `client_metadata_url`, the document that stands in for registering) and
    # where the person is sent (`redirect_handler`, step 8-9) and comes back (`callback_handler`, 13)
    provider = OAuthClientProvider(
        server_url=t.url,
        client_metadata=OAuthClientMetadata(
            client_name="Protean",
            redirect_uris=[AnyUrl(f"http://localhost{config.OAUTH_CALLBACK_PATH}")],
            grant_types=["authorization_code", "refresh_token"],
            token_endpoint_auth_method="client_secret_post"
            if t.client_secret
            else "none",
            scope=t.oauth.scopes,
        ),
        storage=store,
        redirect_handler=redirect,
        callback_handler=callback,
        client_metadata_url=config.CLIENT_METADATA_URL,
    )
    store.context = provider.context
    saved = read(t) or {}
    # what the SDK forgets when Protean restarts: when the token ends, and where to refresh it
    provider.context.token_expiry_time = saved.get("expiresAt")
    if saved.get("metadata"):
        provider.context.oauth_metadata = OAuthMetadata.model_validate(
            saved["metadata"]
        )
    _providers[t.key] = ((t, config.CLIENT_METADATA_URL), provider)
    return provider


def auth_for(t: Target) -> httpx2.Auth | None:
    """The auth to connect to `t` with, or None when it was never signed in to (a server that wants
    a sign-in is then found out by its answer)."""
    saved = read(t)
    return shared(t) if saved and saved.get("tokens") else None


def forget(scope: values.Scope, name: str) -> None:
    """Drop the auths in memory of a family, when its folder is replaced or removed."""
    for key in [k for k in _providers if k[:2] == (scope, name)]:
        del _providers[key]


async def _revoke(t: Target, saved: dict) -> None:
    """R2: tell the sign-in server to forget the tokens, if it can be told (RFC 7009). A server that
    cannot, or does not answer, does not stop a sign-out."""
    import httpx2

    metadata = saved.get("metadata") or {}
    endpoint = metadata.get("revocation_endpoint")
    tokens = saved.get("tokens") or {}
    client = (saved.get("client") or {}).get("client_id") or t.oauth.client_id
    if not endpoint or not client:
        return
    hint = "refresh_token" if tokens.get("refresh_token") else "access_token"
    data = {"token": tokens.get(hint), "token_type_hint": hint, "client_id": client}
    if t.client_secret:
        data["client_secret"] = t.client_secret
    try:
        async with httpx2.AsyncClient(
            timeout=10, event_hooks={"request": [request_guard(t.url)]}
        ) as http:
            await http.post(endpoint, data=data)
    except Exception:
        log.info("Could not revoke the sign-in of %s", t.key[3], exc_info=True)


async def sign_out(t: Target) -> None:
    """R2: revoke the sign-in of `t` where the server allows it, then delete it."""
    saved = read(t)
    if saved and saved.get("tokens"):
        await _revoke(t, saved)
    _providers.pop(t.key, None)
    _drop(t.key)


def _http_entries(family: dict) -> dict[tuple[str, str], str]:
    """(agent id, MCP id) -> address, for every entry of the family that can sign in."""
    found: dict[tuple[str, str], str] = {}
    stack = [family.get("agents")]
    while stack:
        agent = stack.pop()
        if not isinstance(agent, dict):
            continue
        for mcp in agent.get("mcps") or []:
            if not isinstance(mcp, dict) or mcp.get("transport") == "stdio":
                continue
            if mcp.get("managedBy") == "harness":
                address = local_url(mcp.get("port"), mcp.get("path"))
            else:
                address = mcp.get("url")
            own = [str(n).lower() for n in mcp.get("clientHeaders") or []]
            if address and "authorization" not in own:
                found[(agent.get("id"), mcp.get("id"))] = address
        stack += agent.get("sub-agents") or []
    return found


def prune(scope: values.Scope, name: str, family: dict) -> None:
    """Delete the sign-ins that no entry of `family` can use any more: its entry is gone, sends its
    own Authorization, or is at another address."""
    root = values.folder(scope, name) / "mcps"
    wanted = _http_entries(family)
    for file in sorted(root.glob("*/*.json")):
        key: Key = (scope, name, file.parent.name, file.stem)
        saved = _load(key)
        if saved is not None and wanted.get((key[2], key[3])) != saved.get("url"):
            _providers.pop(key, None)
            _drop(key)  # its key, and the file and folders if that leaves them empty
