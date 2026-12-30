"""Compacting an agent's history: when it is due, how much of it is kept as it is, and the summary
that replaces the rest.

It is written as `compact_start`, the summary request and its tries, then `compact_end`. Normal
requests skip all of that and send the summary (see store.context and history.py). No row is ever
changed or removed.
"""

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace

from protean import config
from protean.chat import store
from protean.chat.schemas import (
    AssistantData,
    CompactEndData,
    EntryData,
    HarnessData,
    MediaBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultData,
    UserData,
)
from protean.providers.adapter import Adapter
from protean.providers.generate import generate
from protean.providers.history import RESTATED, build_request, shorten, text_request
from protean.providers.token_count import CHARS_PER_TOKEN
from protean.runtime import agent_setup, live

CUT = "[Older messages were left out: they could not be summarized.]"
# the failures a request causes itself; the others are the provider's, and keep the history
ABOUT_THE_REQUEST = ("context_overflow", "invalid_request")
TRIES = 2  # summaries the model may fail to give before the oldest turns are cut


# ---- size and need ----------------------------------------------------------------------------------------


def tokens(text: str) -> int:
    return round(len(text) / CHARS_PER_TOKEN)


def size(entry: store.Entry) -> int:
    """About how many tokens an entry takes in a request."""
    data = entry.data
    total = 4  # what each message takes besides what it says
    for block in getattr(data, "content", []):
        match block:
            case TextBlock(text=text):
                # a model is sent only so much of a tool's output
                cut = shorten(text) if isinstance(data, ToolResultData) else text
                total += tokens(cut)
            case ThinkingBlock(text=text):
                total += tokens(text)
            case ToolCallBlock(name=name, args=args):
                total += tokens(name + json.dumps(args))
            case MediaBlock():
                total += config.IMAGE_TOKENS
    return total


def request_size(db, agent: str) -> int:
    """About how large the agent's next request is: what the provider measured of its last one,
    and an estimate of what was added since."""
    return _size(db, agent, store.context(db, agent))


def _size(db, agent: str, history: store.Context) -> int:
    measured = next(
        (e for e in reversed(history.entries) if _measured(e, after=history.compacted)),
        None,
    )
    if measured:
        known = _prompt_tokens(measured) + measured.data.usage.output
        added = [e for e in history.entries if e.seq > measured.seq]
    else:
        known, added = _fixed_size(db, agent, history), history.entries
    return known + sum(size(e) for e in added)


def _fixed_size(db, agent: str, history: store.Context) -> int:
    """About how large a request is without any entry: the system prompt, tools and summary."""
    prompt = store.prompt_in_use(db, agent)
    tools = [
        t.model_dump(include={"name", "description", "input_schema"})
        for t in prompt.tools or []
    ]
    return tokens((prompt.system or "") + json.dumps(tools) + (history.summary or ""))


def due(db, agent: str, compact_at: int | None, queued: Sequence[str] = ()) -> bool:
    """Whether the next request, with the messages not written yet (`queued`), would reach
    `compact_at` tokens."""
    if compact_at is None:
        return False
    history = store.context(db, agent)
    if not history.entries or _fixed_size(db, agent, history) >= compact_at:
        return False  # compacting could not bring it under
    if history.compacted:
        first = next(
            (e for e in history.entries if _measured(e, after=history.compacted)),
            None,
        )
        turn = store.last_turn(db, agent)
        if first and first.turn == turn and _prompt_tokens(first) >= compact_at:
            return False  # it did not bring this turn's requests under: not again in it
    added = sum(tokens(text) for text in queued)
    return _size(db, agent, history) + added >= compact_at


def _measured(entry: store.Entry, *, after: int) -> bool:
    data = entry.data
    return (
        isinstance(data, AssistantData)
        and entry.seq > after
        and data.stop != "error"
        and _prompt_tokens(entry) > 0
    )


def _prompt_tokens(entry: store.Entry) -> int:
    usage = entry.data.usage
    return usage.input + usage.cache_read + usage.cache_write


def unfinished(db, agent: str) -> store.Entry | None:
    """The start of the agent's compaction that has not ended."""
    rows = store.own(db, agent, ("compact_start", "compact_end"))
    return rows[-1] if rows and rows[-1].type == "compact_start" else None


def waiting(db, agent: str) -> bool:
    """Whether one asked for while the agent was idle waits for its next turn: the model has not
    answered it. (A parent's message may be written after the request, when Stop drops it.)"""
    start = unfinished(db, agent)
    if start is None or start.data is None or start.data.reason != "manual":
        return False
    return not any(e.seq > start.seq for e in store.own(db, agent, ("assistant",)))


# ---- what is kept ------------------------------------------------------------------------------------------


def keep_point(entries: Sequence[store.Entry], budget: int) -> int | None:
    """The seq from which entries are kept as they are, None to keep none: the last two turns, or
    as much of them as `budget` tokens hold, cut between steps. The oldest turn is always
    summarized, so with one turn that fits nothing is kept."""
    sent = [
        e
        for e in entries
        if e.type in ("user", "assistant", "tool_result", "harness")
        and not (isinstance(e.data, HarnessData) and e.data.kind in RESTATED)
    ]
    turns = sorted({e.turn for e in sent})
    if not turns:
        return None
    sizes = [size(e) for e in sent]
    if len(turns) == 1 and sum(sizes) <= budget:
        return None
    recent = set(turns[-1:] if len(turns) <= 2 else turns[-2:])
    answered = {e.data.call_id for e in sent if isinstance(e.data, ToolResultData)}
    waiting_for: set[str] = set()  # calls whose results are still to come
    for i, entry in enumerate(sent):
        between = entry.type != "tool_result" and not waiting_for
        if i and between and entry.turn in recent and sum(sizes[i:]) <= budget:
            return entry.seq
        if isinstance(entry.data, AssistantData):
            calls = {
                b.call_id for b in entry.data.content if isinstance(b, ToolCallBlock)
            }
            waiting_for = calls & answered
        elif isinstance(entry.data, ToolResultData):
            waiting_for.discard(entry.data.call_id)
    return None


# ---- the summary -------------------------------------------------------------------------------------------


async def summarize(
    chat: live.LiveChat,
    agent: str,
    setup: agent_setup.Setup,
    adapter: Adapter,
    record: Callable[[EntryData], None],
) -> tuple[CompactEndData, str | None]:
    """Ask the agent's model for a summary of its history: what `compact_end` says, and, when it
    says nothing, why. The request is the history as it is, so the provider's cache is used; one
    too large for that is sent as text, in pieces if need be."""
    db = chat.db
    history = store.context(db, agent)  # before the request is written
    window = setup.window
    budget = min(config.KEEP_TOKENS, window // 4) if window else config.KEEP_TOKENS
    keep = keep_point(history.entries, budget)
    prompt = store.prompt_in_use(db, agent)
    record(UserData(content=[TextBlock(text=setup.summary_prompt)]))
    asked_at = store.last_seq(db)
    key = f"{chat.id}:{agent}"

    def whole(failed: list[AssistantData]):
        now = store.context(db, agent)
        now = replace(now, entries=[e for e in now.entries if e.seq <= asked_at])
        return build_request(
            now,
            setup.target,
            system=prompt.system or "",
            tools=prompt.tools or [],
            cache_key=key,
            blob=lambda digest: store.read_blob(chat.folder, digest),
            failed=failed,
        )

    headroom = min(config.RESERVE_TOKENS, window // 2) if window else 0
    fits = not window or request_size(db, agent) < window - headroom
    failures = 0
    while fits and failures < TRIES:
        reply = await _ask(adapter, whole, record)
        if text := _summary(reply):
            return CompactEndData(text=text, keep_from=keep), None
        if not reply.error:
            failures += 1
        elif _from_request(reply.error.code):
            break
        else:
            return CompactEndData(), reply.error.message

    # as text, a piece at a time, each piece adding to the summary of those before it
    room = config.UNKNOWN_WINDOW_CHARS
    if window:
        room = max(2_000, int((window - headroom) * CHARS_PER_TOKEN / 2))
    parts = _pieces(transcript(history.entries), room)
    summary, done = history.summary, 0
    while done < len(parts) and failures < TRIES:
        before = f"<checkpoint>\n{summary}\n</checkpoint>\n\n" if summary else ""
        text = f"{before}<conversation>\n{parts[done]}\n</conversation>\n\n{setup.summary_prompt}"

        def piece(failed: list[AssistantData], text: str = text):
            return text_request(
                setup.target, prompt.system or "", text, cache_key=key, failed=failed
            )

        reply = await _ask(adapter, piece, record)
        if made := _summary(reply):
            summary, done = made, done + 1
        elif reply.error and not _from_request(reply.error.code):
            return CompactEndData(), reply.error.message
        else:
            failures += 1
    if done == len(parts) and summary:
        return CompactEndData(text=summary, keep_from=keep), None
    return _cut(history, setup), None


async def _ask(
    adapter: Adapter, build: Callable, record: Callable[[EntryData], None]
) -> AssistantData:
    """One try at a summary, with the retries of a failing provider; each is recorded."""
    reply = None
    async for item in generate(adapter, build):
        if isinstance(item, AssistantData):
            record(item)
            reply = item
    assert reply
    return reply


def _summary(reply: AssistantData) -> str | None:
    """The reply's summary, if it gave one: text that ended by itself, calling nothing."""
    calls = any(isinstance(b, ToolCallBlock) for b in reply.content)
    if reply.stop != "end_turn" or calls:
        return None
    texts = [b.text for b in reply.content if isinstance(b, TextBlock)]
    return "\n".join(texts).strip() or None


def _from_request(code: str) -> bool:
    return code in ABOUT_THE_REQUEST or code.startswith("rejected_")


def _cut(history: store.Context, setup: agent_setup.Setup) -> CompactEndData:
    """The model cannot summarize: the oldest turns are left out, with a note."""
    budget = (setup.compact_at or 2 * config.KEEP_TOKENS) // 2
    text = f"{history.summary}\n\n{CUT}" if history.summary else CUT
    return CompactEndData(text=text, keep_from=keep_point(history.entries, budget))


def transcript(entries: Iterable[store.Entry]) -> list[str]:
    """A history as text, a part for each message and call, long results cut."""
    parts = []
    for entry in entries:
        match entry.data:
            case UserData(content=content):
                parts.append(f"[User]: {_said(content)}")
            case AssistantData(content=content, stop=stop) if stop not in (
                "error",
                "refusal",
            ):
                if text := _said(b for b in content if isinstance(b, TextBlock)):
                    parts.append(f"[Assistant]: {text}")
                parts += [
                    f"[Assistant calls {b.name}]: {json.dumps(b.args, ensure_ascii=False)}"
                    for b in content
                    if isinstance(b, ToolCallBlock)
                ]
            case ToolResultData(name=name, content=content):
                text = _said(content)
                if len(text) > config.TRANSCRIPT_RESULT_CHARS:
                    text = f"{text[: config.TRANSCRIPT_RESULT_CHARS]} [cut]"
                parts.append(f"[Result of {name}]: {text}")
            case HarnessData(content=content):
                parts.append(f"[Protean]: {_said(content)}")
    return parts


def _said(blocks: Iterable) -> str:
    return "\n".join(
        b.text if isinstance(b, TextBlock) else "[an image or PDF]" for b in blocks
    )


def _pieces(parts: list[str], room: int) -> list[str]:
    """The parts in as few pieces of at most `room` characters as hold them; a longer part is cut."""
    found: list[str] = []
    piece = ""
    for part in (p[:room] for p in parts):
        if piece and len(piece) + len(part) + 2 > room:
            found.append(piece)
            piece = ""
        piece = f"{piece}\n\n{part}" if piece else part
    return [*found, piece] if piece else found
