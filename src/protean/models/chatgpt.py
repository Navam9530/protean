"""Signing in with ChatGPT, and using the sign-in. The calls to OpenAI are in integrations/openai/oauth.py
(read its doc for the steps); this is what Protean does around them.

A sign-in is a stream, like the GitHub and MCP ones: `sign_in` listens on this machine for the browser
coming back, tells the UI what to open (`url`), waits (the person is in the browser), and ends with
the connection that was saved (`done`) or with an error. Closing the stream ends the sign-in: the
listener is closed, and nothing is kept.

Only one sign-in goes on at a time. A callback that does not carry this sign-in's `state` is ignored
(the browser that was sent from here knows it, nothing else does), so a stray request cannot end it.

Signing in again (`reconnect`) is for a connection whose sign-in ended, or whose plan has to be
chosen again: it asks for the client OpenAI made for that account, and the connection keeps its id,
which is what the agents that use it hold. It must be the same account: the new id token's `sub` is
compared with the one that was kept, before anything is replaced.

A sign-in that ended (OpenAI would not renew it) or was signed out keeps the account (the client OpenAI
made for it, who it is, its email) and drops its tokens, so that signing in again makes no new client.
Deleting forgets all of it. Both ask OpenAI to end the sign-in first, and say when it did not confirm.

A connection is a ChatGPT sign-in when its credential is `oauth`. `access_token` is what a request
to OpenAI uses: it renews the token first when it is about to end, and keeps the new refresh token
before it goes on (the old one is no longer good). The loop that makes the requests comes later; it
must also use the Responses API (the tokens of a sign-in reach only that one), and never switch from
one ChatGPT account to another when a plan's limit is reached (OpenAI's terms forbid it).
"""

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit

from protean import config
from protean.core import loopback
from protean.core.errors import (
    BUSY,
    CONFLICT,
    INVALID_REQUEST,
    NOT_FOUND,
    OPENAI_UNREACHABLE,
    SIGN_IN_ENDED,
    SIGN_IN_FAILED,
    AppError,
)
from protean.core.sse import Event
from protean.identity import profile
from protean.integrations.openai import oauth
from protean.models import store
from protean.models.schemas import LABEL_MAX, Connection, OAuth

log = logging.getLogger(__name__)

CALLBACK_PATH = "/auth/callback"
UNREACHABLE = "Could not reach OpenAI. Check your connection."
ANOTHER_ACCOUNT = (
    "ChatGPT answered for another account than the one being signed in again. "
    "Sign in with the same account."
)


@dataclass
class _Going:
    state: str
    deliver: Callable[[dict[str, str]], None]


_going: _Going | None = None  # the sign-in that is going on, for `paste`
_renewing: dict[str, asyncio.Task[str]] = {}  # the renewals going on, by connection


def _oauth(connection: Connection) -> OAuth:
    if not isinstance(connection.credential, OAuth):
        raise AppError(409, CONFLICT, "That is a key, not a sign-in.")
    return connection.credential


def _live(connection: Connection) -> tuple[OAuth, str, str]:
    """The sign-in with its access and refresh tokens, or `sign_in_ended` when it has none."""
    held = _oauth(connection)
    if held.ended or held.access is None or held.refresh is None:
        raise _ended()
    return held, held.access, held.refresh


def _unique(base: str) -> str:
    """`base`, or `base 2`, `base 3`...: a label no other OpenAI key has."""
    taken = {c.label.casefold() for c in store.connections() if c.provider == "openai"}
    label, n = base[:LABEL_MAX], 1
    while label.casefold() in taken:
        n += 1
        suffix = f" {n}"
        label = f"{base[: LABEL_MAX - len(suffix)]}{suffix}"
    return label


def _before(label: str | None, reconnect: str | None) -> Connection | None:
    """What a sign-in that is about to start must be sure of, before a listener is opened: the
    connection to sign in again exists and is a sign-in, and a label that was chosen is free."""
    existing = None
    if reconnect is not None:
        existing = store.get(reconnect)
        _oauth(existing)
    if label is not None:
        store.check_label("openai", label, except_id=existing.id if existing else None)
    return existing


def _refused(params: dict[str, str]) -> AppError | None:
    """What the browser came back with when the person said no, or OpenAI did."""
    error = params.get("error")
    if not error:
        return None
    if error == "access_denied":
        return AppError(
            422, SIGN_IN_FAILED, "You did not allow the sign-in on ChatGPT."
        )
    said = (params.get("error_description") or error)[:200]
    return AppError(422, SIGN_IN_FAILED, f"ChatGPT would not sign you in: {said}")


async def _finish(
    params: dict[str, str],
    *,
    verifier: str,
    nonce: str,
    redirect: str,
    existing: Connection | None,
    label: str | None,
    background: bool,
) -> Connection:
    """Steps 8-10: the code for the tokens, the id token checked, and the connection kept (a new one,
    or the one signed in again, in its place, when it is the same account)."""
    if (wrong := _refused(params)) is not None:
        raise wrong
    code = params.get("code")
    if not code:
        raise AppError(422, SIGN_IN_FAILED, "ChatGPT did not send a code. Try again.")
    sent = params.get("client_id")
    before = _oauth(existing) if existing else None
    if before is not None:
        client_id = before.client_id
        if sent and sent != client_id:
            raise AppError(422, SIGN_IN_FAILED, ANOTHER_ACCOUNT)
    else:
        client_id = sent or ""
        if not client_id:
            raise AppError(
                422,
                SIGN_IN_FAILED,
                "ChatGPT did not say which client it made for this sign-in. Try again.",
            )
    try:
        tokens = await oauth.exchange(code, client_id, redirect, verifier)
        if tokens.id_token is None:
            raise oauth.SignInRefused("The sign-in did not return an id token.")
        who = await oauth.verify_id_token(tokens.id_token, client_id, nonce)
    except oauth.SignInRefused as refused:
        raise AppError(422, SIGN_IN_FAILED, str(refused)) from None
    except oauth.OpenAIUnavailable:
        raise AppError(502, OPENAI_UNREACHABLE, UNREACHABLE) from None
    if before is not None and before.subject not in (None, who.subject):
        # a valid sign-in, but not of the account that is being signed in again: nothing is replaced
        await _discard(client_id, tokens.refresh)
        raise AppError(422, SIGN_IN_FAILED, ANOTHER_ACCOUNT)
    credential = OAuth(
        type="oauth",
        access=tokens.access,
        refresh=tokens.refresh,
        expires_at=tokens.expires_at,
        client_id=client_id,
        subject=who.subject,
        email=who.email or (before.email if before else None),
        background=background,
    )
    if existing is not None:
        return store.replace(
            existing.model_copy(  # keeps what is not the sign-in's, such as the default model
                update={"label": label or existing.label, "credential": credential}
            )
        )
    return store.add(
        Connection(
            id=store.new_id(),
            provider="openai",
            label=label
            or _unique(f"ChatGPT ({who.email})" if who.email else "ChatGPT"),
            credential=credential,
        )
    )


async def sign_in(
    *, label: str | None, background: bool, reconnect: str | None
) -> AsyncGenerator[Event]:
    """Events: `url` ({authorizationUrl, redirectUri}): the person is to open it; then one `done`
    ({connection}: the one saved) or an error. `label` None: ChatGPT (and the account's email).
    `background`: the person agreed that runs in the background may use this plan."""
    global _going
    # Step 1 arrived (the route opened this stream). Step 2: one at a time, what must hold, then listen
    if _going is not None:
        raise AppError(409, BUSY, "A sign-in with ChatGPT is already going on.")
    existing = _before(label, reconnect)
    host = (
        profile.openai_host_id()
    )  # made now if this is the first sign-in of this installation
    pair = oauth.pkce()
    state, nonce = oauth.random_value(), oauth.random_value()
    came: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()

    def deliver(params: dict[str, str]) -> None:
        # Step 7, from the listener (or `paste`): it counts only with this sign-in's state
        if secrets.compare_digest(params.get("state", ""), state) and not came.done():
            came.set_result(params)

    listener, port = await loopback.listen(CALLBACK_PATH, None, deliver)
    redirect = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
    _going = _Going(state, deliver)
    try:
        again = _oauth(existing) if existing else None
        # Step 3: tell the UI where to send the person (4 is its click, 5 and 6 the browser's)
        yield (
            "url",
            {
                "authorizationUrl": oauth.authorize_url(
                    client_id=again.client_id if again else None,
                    host_id=host,
                    redirect_uri=redirect,
                    state=state,
                    nonce=nonce,
                    challenge=pair.challenge,
                    login_hint=again.email if again else None,
                ),
                "redirectUri": redirect,
            },
        )
        try:
            # the person is in the browser: wait for step 7
            params = await asyncio.wait_for(came, config.OAUTH_SIGNIN_TIMEOUT)
        except TimeoutError:
            raise AppError(
                422, SIGN_IN_FAILED, "The sign-in was not finished in time. Try again."
            ) from None
        # Steps 8-10 (`_finish`), then step 11: the router gives the UI the list's view of the result
        yield (
            "done",
            {
                "connection": await _finish(
                    params,
                    verifier=pair.verifier,
                    nonce=nonce,
                    redirect=redirect,
                    existing=existing,
                    label=label,
                    background=background,
                )
            },
        )
    finally:
        _going = None
        listener.close()
        await listener.wait_closed()


def paste(text: str) -> None:
    """Step 7 by hand: the address the person's browser ended at, pasted, for when it could not
    reach Protean (it runs on another machine): what the listener would have been given."""
    if _going is None:
        raise AppError(404, NOT_FOUND, "No sign-in with ChatGPT is going on.")
    parts = urlsplit(text.strip())
    params = dict(parse_qsl(parts.query))
    if parts.path != CALLBACK_PATH or not ({"code", "error"} & params.keys()):
        raise AppError(
            422,
            INVALID_REQUEST,
            f"That is not the address the browser ended at: it looks like "
            f"http://127.0.0.1:PORT{CALLBACK_PATH}?code=…",
        )
    if not secrets.compare_digest(params.get("state", ""), _going.state):
        raise AppError(422, INVALID_REQUEST, "That address is not from this sign-in.")
    _going.deliver(params)


def _ended() -> AppError:
    return AppError(401, SIGN_IN_ENDED, "The ChatGPT sign-in has ended. Sign in again.")


def _end(connection_id: str, *, signed_out: bool) -> Connection:
    """The sign-in is over (OpenAI would not renew it, or the person signed out): drop the tokens and
    keep the account, so that signing in again asks for the same client. The Models screen says which."""
    current = store.get(connection_id)
    gone = {"access": None, "refresh": None, "expires_at": 0, "ended": True}
    ended = _oauth(current).model_copy(update={**gone, "signed_out": signed_out})
    return store.replace(current.model_copy(update={"credential": ended}))


async def _renew(connection_id: str) -> str:
    # Read again: while this waited, the sign-in may have been renewed, done again or removed.
    current = store.get(connection_id)
    held, access, refresh = _live(current)
    if held.expires_at - config.OPENAI_REFRESH_MARGIN > time.time():
        return access
    # R1: OpenAI is asked for a new pair, and a code of `ENDED_BY` means the sign-in is over
    try:
        tokens = await oauth.refresh(held.client_id, refresh)
    except oauth.SignInEnded:
        with contextlib.suppress(AppError):  # gone meanwhile: nothing to end
            _end(connection_id, signed_out=False)
        raise _ended() from None
    except oauth.OpenAIUnavailable:
        raise AppError(502, OPENAI_UNREACHABLE, UNREACHABLE) from None
    except oauth.SignInRefused as refused:
        raise AppError(502, SIGN_IN_FAILED, str(refused)) from None
    _, access_now, refresh_now = _live(store.get(connection_id))
    if refresh_now != refresh:
        return access_now  # signed in again while OpenAI was asked: the new pair is not ours to keep
    store.replace(
        current.model_copy(
            update={
                "credential": held.model_copy(
                    update={
                        "access": tokens.access,
                        "refresh": tokens.refresh,
                        "expires_at": tokens.expires_at,
                    }
                )
            }
        )
    )
    return tokens.access


async def access_token(connection_id: str) -> str:
    """The access token of a ChatGPT sign-in, for a request to OpenAI. One that ends within the margin
    is renewed first, and the new pair is kept before the token is returned. Callers that ask at the
    same time renew once, and a caller that goes away does not stop it (a refresh token is good once:
    losing the new one would end the sign-in)."""
    held, access, _ = _live(store.get(connection_id))
    if held.expires_at - config.OPENAI_REFRESH_MARGIN > time.time():
        return access
    task = _renewing.get(connection_id)
    if task is None:
        task = asyncio.ensure_future(_renew(connection_id))
        _renewing[connection_id] = task

        def done(finished: asyncio.Task[str]) -> None:
            _renewing.pop(connection_id, None)
            if not finished.cancelled():
                finished.exception()  # seen: whoever waited gets it, and no one may be left

        task.add_done_callback(done)
    return await asyncio.shield(task)


async def revoke(connection: Connection) -> bool:
    """R2: ask OpenAI to end a sign-in that is being signed out or deleted. A try, not a promise: that
    must work with no network, and a token that is not revoked ends unused. Says whether OpenAI
    confirmed, for the person to be told; a sign-in that has no tokens left has nothing to end."""
    held = _oauth(connection)
    if held.ended or held.refresh is None:
        return True
    try:
        await asyncio.wait_for(
            oauth.revoke(held.client_id, held.refresh), config.OPENAI_REVOKE_TIMEOUT
        )
    except (oauth.OpenAIUnavailable, oauth.SignInRefused, TimeoutError) as failed:
        log.warning(
            "OpenAI did not confirm that the sign-in ended (%s); it is dropped here",
            type(failed).__name__,
        )
        return False
    return True


async def _discard(client_id: str, refresh_token: str) -> None:
    """Tokens that will not be kept (another account's): a try to have OpenAI end them."""
    with contextlib.suppress(
        oauth.OpenAIUnavailable, oauth.SignInRefused, TimeoutError
    ):
        await asyncio.wait_for(
            oauth.revoke(client_id, refresh_token), config.OPENAI_REVOKE_TIMEOUT
        )


async def sign_out(connection_id: str) -> tuple[Connection, bool]:
    """Sign out (R2): OpenAI is asked to end the sign-in, and the tokens are dropped whether or not it
    confirmed. The connection stays with what says which account it is, so that signing in again asks
    for the same client and makes no new one. Returns it as it is now, and whether OpenAI confirmed."""
    _oauth(store.get(connection_id))  # not there, or a key: said before anything waits
    renewing = _renewing.get(connection_id)
    # a renewal holds the newest refresh token: that is the one to end
    if renewing is not None:
        with contextlib.suppress(Exception):
            await asyncio.shield(renewing)
    confirmed = await revoke(store.get(connection_id))
    return _end(connection_id, signed_out=True), confirmed
