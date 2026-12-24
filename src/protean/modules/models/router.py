import contextlib
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from protean import config
from protean.core.errors import CONFLICT, INVALID_REQUEST, AppError
from protean.core.patterns import ConnectionId
from protean.core.sse import Event, sse_response
from protean.core.storage import read_json
from protean.family import settings as settings_store
from protean.family.folder import agent_ids, current, family_names
from protean.modules.models.schemas import (
    Change,
    ChatgptSignIn,
    KeyOut,
    ModelsOut,
    NewKey,
    Pasted,
    ProviderOut,
    Public,
    Removed,
    SignedOut,
    UsageOut,
    invalid,
    public,
)
from protean.providers import catalogue, chatgpt
from protean.providers import connections as store
from protean.providers.schemas import ApiKey, Connection, OAuth

router = APIRouter(prefix="/models", tags=["models"])


@router.get("", response_model=ModelsOut, response_model_exclude_none=True)
async def list_keys() -> ModelsOut:
    """Everything the Models screen shows: the keys and sign-ins, in the order they were made
    (never what they hold), and what its forms offer (model names, without the deprecated ones,
    and the thinking efforts). Nothing else of the catalogue leaves the backend."""
    return ModelsOut(
        providers=[ProviderOut.model_validate(p) for p in config.PROVIDERS],
        connections=[public(c) for c in store.connections()],
        models={p: catalogue.names(p) for p in catalogue.load().root},
        efforts=list(config.EFFORTS),
        default_effort=config.DEFAULT_EFFORT,
    )


@router.post(
    "", response_model=Public, response_model_exclude_none=True, status_code=201
)
async def add_key(body: NewKey) -> Public:
    """Add an API key. 409 `already_exists` when the provider already has a key with that label."""
    made = Connection(
        id=store.new_id(),
        provider=body.provider,
        label=body.label,
        credential=ApiKey(type="apiKey", key=body.key, base_url=body.base_url),
    )
    return public(store.add(made))


@router.patch(
    "/{connection_id}",
    response_model=list[Public],
    response_model_exclude_none=True,
)
async def change_key(connection_id: ConnectionId, body: Change) -> list[Public]:
    """Rename a connection, replace its key, change or take away its base URL, or make it the
    default. Answers with every connection: making one the default changes another one too."""
    current = store.get(connection_id)
    given = body.model_fields_set
    ok_for_oauth = {"label", "background", "default", "default_model", "default_effort"}
    if isinstance(current.credential, OAuth) and given - ok_for_oauth:
        raise AppError(
            422,
            INVALID_REQUEST,
            "A sign-in has only a label, background runs and the default model to change.",
        )
    if not isinstance(current.credential, OAuth) and "background" in given:
        raise AppError(422, INVALID_REQUEST, "Only a sign-in has background runs.")
    credential = current.credential.model_dump(by_alias=True, exclude_none=True)
    if body.background is not None:
        credential["background"] = body.background
    if body.key is not None:
        credential["key"] = body.key
    if "base_url" in given:
        if body.base_url is None:
            credential.pop("baseUrl", None)
        else:
            credential["baseUrl"] = body.base_url
    default_model = (
        body.default_model if "default_model" in given else current.default_model
    )
    if body.default and default_model is None:
        default_model = catalogue.preferred(current.provider)
        if default_model is None:
            raise AppError(
                422,
                INVALID_REQUEST,
                "The catalogue has no preferred model for this provider.",
            )
    try:
        changed = Connection.model_validate(
            {
                "id": current.id,
                "provider": current.provider,
                "label": body.label or current.label,
                "credential": credential,
                "default": body.default if "default" in given else current.default,
                "defaultModel": default_model,
                "defaultEffort": body.default_effort
                if "default_effort" in given
                else current.default_effort,
            }
        )
    except ValidationError as exc:
        raise invalid(exc) from None
    store.replace(changed)
    return [public(c) for c in store.connections()]


@router.delete(
    "/{connection_id}",
    status_code=204,
    responses={
        200: {
            "model": Removed,
            "description": "Removed, but OpenAI did not confirm the end.",
        }
    },
)
async def delete_key(connection_id: ConnectionId) -> Response:
    """Forget a connection, and with it what says which account a sign-in was (signing in again makes
    a new client: sign out instead to keep it). Agents that use it will be told it is gone when they
    run. A ChatGPT sign-in is first ended at OpenAI (it tries for a few seconds and goes on without
    it: this works with no network). 204 when nothing is left to say; 200 `{revoked: false}` when
    OpenAI did not confirm that the sign-in ended, for the person to be told."""
    found = store.get(connection_id)
    confirmed = True
    if isinstance(found.credential, OAuth):
        confirmed = await chatgpt.revoke(found)
    store.remove(connection_id)
    if confirmed:
        return Response(status_code=204)
    return JSONResponse({"revoked": False})


@router.post(
    "/{connection_id}/sign-out",
    response_model=SignedOut,
    response_model_exclude_none=True,
)
async def sign_out(connection_id: ConnectionId) -> SignedOut:
    """Sign out of ChatGPT on this device. OpenAI is asked to end the sign-in (a try of a few seconds)
    and the tokens are dropped either way; `revoked` says whether OpenAI confirmed. The connection stays,
    with the account it was, so that signing in again makes no new client. 409 for a key."""
    changed, confirmed = await chatgpt.sign_out(connection_id)
    return SignedOut(connection=public(changed), revoked=confirmed)


@router.get("/{connection_id}/usage", response_model=UsageOut)
async def get_usage(connection_id: ConnectionId) -> UsageOut:
    """Where a connection is used, for the confirmation before it is removed."""
    default = store.default_connection()
    is_default = default is not None and default.id == connection_id
    families = agents = 0
    for name in family_names():
        scope = current(name)
        root = config.DRAFTS_DIR if scope == "draft" else config.FAMILIES_DIR
        ids = agent_ids(read_json(root / name / "family.json") or {})
        stored = settings_store.read_all(scope, name)
        chosen = [stored[i].connection_id if i in stored else None for i in ids]
        used = chosen.count(connection_id) + (chosen.count(None) if is_default else 0)
        families += bool(used)
        agents += used
    return UsageOut(families=families, agents=agents)


@router.post("/{connection_id}/key", response_model=KeyOut)
async def show_key(connection_id: ConnectionId) -> KeyOut:
    """The key itself, for the eye button. A POST so that the origin check of the local guard
    refuses other websites. A sign-in has no key to show."""
    found = store.get(connection_id)
    if not isinstance(found.credential, ApiKey):
        raise AppError(409, CONFLICT, "This is a sign-in: there is no key to show.")
    return KeyOut(key=found.credential.key)


async def _signing_in(body: ChatgptSignIn) -> AsyncGenerator[Event]:
    async with contextlib.aclosing(
        chatgpt.sign_in(
            label=body.label,
            background=body.background,
            reconnect=body.connection_id,
        )
    ) as events:
        async for event, data in events:
            if (
                event == "done"
            ):  # what is saved goes out as the list shows it: never its tokens
                data = {
                    "connection": public(data["connection"]).model_dump(
                        by_alias=True, exclude_none=True
                    )
                }
            yield event, data


@router.post("/openai/chatgpt/sign-in")
async def chatgpt_sign_in(body: ChatgptSignIn) -> StreamingResponse:
    """Sign in with ChatGPT, streaming the progress.

    Events: `url` ({authorizationUrl, redirectUri}): the person is to open it; then one `done`
    ({connection}) or one `error` (`sign_in_failed`, `openai_unreachable`, `busy`, `already_exists`
    when the label is taken, `not_found` for a connection to sign in again that is not there). The
    stream is the sign-in: closing it ends it.
    """
    return sse_response(_signing_in(body))


@router.post("/openai/chatgpt/callback", status_code=204)
async def chatgpt_callback(body: Pasted) -> Response:
    """Give the sign-in going on the address the browser ended at, for when it could not reach
    Protean (which runs on another machine)."""
    chatgpt.paste(body.url)
    return Response(status_code=204)
