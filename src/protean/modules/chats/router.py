"""Chats: starting one, sending messages, stopping, compacting, and watching an agent.

Watching is a stream that only the viewer's side ends early: it sends the latest page and then
what happens, numbered by the entries themselves, and ends with `done` when the agent has nothing
more to do. It is opened again after sending a message, or when the page comes back into view.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Response
from fastapi.responses import StreamingResponse

from protean import config
from protean.chat import index, store
from protean.core.errors import CONFLICT, NOT_FOUND, AppError
from protean.core.patterns import Name
from protean.modules.chats import view
from protean.modules.chats.schemas import ChatOut, Message, Returned, Sent, Waiting
from protean.runtime import live, loop
from protean.runtime.results import media_type

router = APIRouter(tags=["chats"])

ChatId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
Digest = Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")]
AgentName = Annotated[str, Path(min_length=1, max_length=200)]


def _title(text: str) -> str:
    """The first words of a chat's first message."""
    line = " ".join(text.split())
    if len(line) <= config.TITLE_CHARS:
        return line
    return f"{line[: config.TITLE_CHARS].rsplit(' ', 1)[0]}…"


@router.post("/families/{family}/chats", response_model=ChatOut, status_code=201)
async def create_chat(family: Name, body: Message) -> ChatOut:
    """A new chat of a saved family, started by its first message."""
    chat = live.create(family, _title(body.text))
    loop.send(chat, body.text)
    row = index.get(live.index_db(), chat.id)
    assert row is not None
    return ChatOut.model_validate(row.model_dump())


@router.post("/chats/{chat_id}/messages", response_model=Sent, status_code=201)
async def send_message(chat_id: ChatId, body: Message) -> Sent:
    return Sent(id=loop.send(live.load(chat_id), body.text).id)


@router.delete("/chats/{chat_id}/messages/{message_id}", status_code=204)
async def take_back(chat_id: ChatId, message_id: ChatId) -> Response:
    if not loop.unsend(live.load(chat_id), message_id):
        raise AppError(409, CONFLICT, "That message was already delivered.")
    return Response(status_code=204)


@router.post("/chats/{chat_id}/stop", response_model=Returned)
async def stop_chat(chat_id: ChatId) -> Returned:
    chat = live.load(chat_id)
    returned = await loop.stop(chat)
    live.rest(chat)
    return Returned(queued=[Waiting(id=m.id, text=m.text) for m in returned])


@router.post("/chats/{chat_id}/agents/{agent}/compact", status_code=204)
async def compact(chat_id: ChatId, agent: AgentName) -> Response:
    """ "Compact now" and "Apply latest": at the agent's next step, or at the start of its next
    turn."""
    chat = live.load(chat_id)
    loop.ask_compaction(chat, chat.agent(agent))
    return Response(status_code=204)


@router.get("/chats/{chat_id}/agents/{agent}/events")
async def watch_agent(chat_id: ChatId, agent: AgentName) -> StreamingResponse:
    chat = live.load(chat_id)
    found = chat.agent(agent)
    await loop.changes(chat, found)  # for the page: "Apply latest"
    return StreamingResponse(
        _watch(chat, found),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _frame(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


async def _watch(chat: live.LiveChat, agent: live.LiveAgent) -> AsyncIterator[bytes]:
    viewer = live.Viewer()
    agent.viewers.add(viewer)
    try:
        # taken with the viewer already in place and nothing awaited between: every event after
        # this page reaches it, and none twice
        page, ongoing = view.page(chat, agent), loop.ongoing(chat, agent)
        yield _frame("page", page)
        if not ongoing:
            yield _frame("done", {})
            return
        while not viewer.behind:  # a viewer that is too slow opens the stream again
            try:
                name, data = await asyncio.wait_for(
                    viewer.events.get(), config.HEARTBEAT_SECONDS
                )
            except TimeoutError:
                yield b": ping\n\n"
                continue
            yield _frame(name, view.event(name, data))
            if name == "done":
                return
    finally:
        agent.viewers.discard(viewer)
        live.rest(chat)


@router.get("/chats/{chat_id}/agents/{agent}/entries")
async def older_entries(
    chat_id: ChatId,
    agent: AgentName,
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = config.PAGE_SIZE,
) -> dict[str, Any]:
    chat = live.load(chat_id)
    entries, more = view.history(chat, chat.agent(agent).name, before, limit)
    return {"entries": entries, "more": more}


@router.get("/chats/{chat_id}/entries/{seq}")
async def whole_entry(chat_id: ChatId, seq: int) -> dict[str, Any]:
    """One entry with its long results whole."""
    found = store.entry(live.load(chat_id).db, seq)
    if found is None:
        raise AppError(404, NOT_FOUND, "There is no such entry.")
    return view.entry(found, full=True)


@router.get("/chats/{chat_id}/blobs/{digest}")
async def blob(chat_id: ChatId, digest: Digest) -> Response:
    """An image or PDF of the chat."""
    data = store.read_blob(live.load(chat_id).folder, digest)
    if data is None:
        raise AppError(404, NOT_FOUND, "There is no such file.")
    return Response(
        content=data,
        media_type=media_type(data) or "application/octet-stream",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=31536000, immutable",  # named by its content
        },
    )


@router.get("/chats/{chat_id}/snapshots/{digest}")
async def snapshot(chat_id: ChatId, digest: Digest) -> dict[str, Any]:
    """A system prompt and tools an agent was given, for tracing."""
    found = store.prompt(live.load(chat_id).db, digest)
    if found is None:
        raise AppError(404, NOT_FOUND, "There is no such snapshot.")
    return found.model_dump(by_alias=True)
