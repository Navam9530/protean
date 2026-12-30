"""What a request is built from: an agent's history, as the model it goes to can be sent it.

The stored rows never change. What a request leaves out or rewrites is decided here, the same way
each time, so the provider's cache still matches:

- After a compaction its summary comes first, after what the agent has.
- A reply's thinking, and a provider's ids and signatures, go back only to the provider,
  connection and API that sent them.
- Claude and OpenAI tie thinking to everything before it, so a reply made before the system prompt,
  the tools, the history or what this model can see changed goes without its thinking.
- Failed tries are left out. So is a refused reply, and what it was given becomes a note.
- An empty reply is left out, as is a call cut off by Stop before it had a result. A call whose
  result was lost gets one that says so.
- What a model cannot be sent (an image, a PDF, what the provider already rejected) is a note.
- Tool call ids are made to fit every provider, and tool output is cut to a size.
- With no tools to offer, old calls and their results are sent as text.
"""

import hashlib
import json
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from protean import config
from protean.chat.schemas import (
    AssistantData,
    HarnessData,
    MediaBlock,
    ReplyBlock,
    SentBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolDef,
    ToolResultData,
    UserData,
)
from protean.chat.store import Context, Entry
from protean.providers.adapter import (
    ANTHROPIC,
    PDF,
    RESPONSES,
    Media,
    ModelTurn,
    Notice,
    Request,
    Target,
    ToolTurn,
    Turn,
    UserTurn,
    takes,
)

NOTICES = ("mcp_down", "mcp_up", "interrupted")  # other harness messages are context
RESTATED = ("family", "family_changed", "running")  # said again after a compaction
CALL_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
REFUSED = "[Left out: the provider refused to answer it.]"
NO_RESULT = "No result: the call was cut off before it finished."


def shorten(text: str) -> str:
    """Long output as a model, or the screen, gets it: its head and its tail."""
    limit = config.TOOL_OUTPUT_CHARS
    if len(text) <= limit:
        return text
    head, tail = limit // 2, limit - limit // 2
    return f"{text[:head]}\n\n[... {len(text) - limit} characters left out ...]\n\n{text[-tail:]}"


def build_request(
    context: Context,
    target: Target,
    *,
    system: str,
    tools: list[ToolDef],
    cache_key: str,
    blob: Callable[[str], bytes | None],
    failed: Sequence[AssistantData] = (),
) -> Request:
    """The next request of an agent. `failed` are the tries already made at this reply."""
    stored = [
        (e.seq, e.data)
        for e in context.entries
        if isinstance(e.data, AssistantData) and e.data.stop == "error"
    ]
    tries = [
        (seq, data, data.error.code)
        for seq, data in [*stored, *((math.inf, d) for d in failed)]
        if data.error and data.model.connection == target.connection.id
    ]

    def last(code: str) -> float:
        return max((seq for seq, _, c in tries if c == code), default=0)

    same_model = [(d, c) for _, d, c in tries if d.model.name == target.model]
    without = set()
    if any(
        c == "rejected_effort" and d.model.effort == target.ref().effort
        for d, c in same_model
    ):
        without.add("effort")
    if any(c == "rejected_summary" for _, c in same_model):
        without.add("summary")
    if last("rejected_thinking") == math.inf:  # this reply: a tool loop may need it off
        without.add("thinking")

    entries = list(context.entries)
    head: list[Turn] = []
    if context.summary is not None:  # first what the agent has, then what happened
        entries = [
            e
            for e in entries
            if not (
                e.seq < context.compacted
                and isinstance(e.data, HarnessData)
                and e.data.kind in RESTATED
            )
        ]
        family = next(
            (
                e
                for e in entries
                if e.seq > context.compacted
                and isinstance(e.data, HarnessData)
                and e.data.kind == "family"
            ),
            None,
        )
        if family:
            entries.remove(family)
            head.append(UserTurn(["\n".join(b.text for b in family.data.content)]))
        head.append(UserTurn([f"<summary>\n{context.summary}\n</summary>"]))

    history = _History(
        target,
        blob,
        bound=max(context.compacted, context.changed),
        thinking_from=last("rejected_thinking"),
        images_from=last("rejected_images"),
        has_tools=bool(tools),
    )
    return Request(
        target,
        system,
        sorted(tools, key=lambda t: t.name),
        [*head, *history.turns(entries)],
        _key(cache_key),
        frozenset(without),
    )


def text_request(
    target: Target,
    system: str,
    text: str,
    *,
    cache_key: str,
    failed: Sequence[AssistantData] = (),
) -> Request:
    """A request of one message and no tools: a summary of a history too big to send as it is."""
    refused = {
        d.error.code.removeprefix("rejected_")
        for d in failed
        if d.error and d.error.code.startswith("rejected_")
    }
    without = frozenset(refused & {"effort", "summary", "thinking"})
    return Request(target, system, [], [UserTurn([text])], _key(cache_key), without)


def _key(cache_key: str) -> str:
    return hashlib.sha256(cache_key.encode()).hexdigest()[:32]


@dataclass
class _History:
    target: Target
    blob: Callable[[str], bytes | None]
    bound: int  # a reply before this has lost what its thinking was tied to
    thinking_from: float  # thinking and signatures before this were rejected
    images_from: float  # images before this were rejected
    has_tools: bool
    seen: set[str] = field(default_factory=set)  # the media types met so far
    lost: bool = False  # a row or a blob that could not be read
    ids: set[str] = field(default_factory=set)

    def turns(self, entries: list[Entry]) -> list[Turn]:
        refused = _refused(entries)
        out: list[Turn] = []
        for i, entry in enumerate(entries):
            match entry.data:
                case None:
                    self.lost = True
                case UserData(content=content):
                    out.append(
                        UserTurn(
                            [REFUSED]
                            if entry.seq in refused
                            else self.content(content, entry.seq)
                        )
                    )
                case HarnessData(kind=kind, content=content):
                    text = "\n".join(b.text for b in content)
                    out.append(
                        Notice(text, kind) if kind in NOTICES else UserTurn([text])
                    )
                case AssistantData(stop=stop) if stop not in ("error", "refusal"):
                    out += self.reply(
                        entry, entry.data, _results(entries[i + 1 :]), refused
                    )
        return out

    def reply(
        self,
        entry: Entry,
        data: AssistantData,
        results: dict[str, Entry],
        refused: set[int],
    ) -> list[Turn]:
        """A reply, and the results of its calls in the order it made them."""
        current = entry.seq >= self.thinking_from
        thinking = current and self.thinking_stands(entry.seq, data)
        blocks: list[ReplyBlock] = []
        dropped = False
        for block in data.content:
            ours = current and self.target.made(block.native)
            if isinstance(block, ThinkingBlock):
                if thinking and ours:
                    blocks.append(block)
                else:
                    dropped = True
            elif isinstance(block, TextBlock):
                # one of only spaces is refused by Claude, and not part of what thinking is tied to
                if block.text.strip() or (ours and block.native):
                    blocks.append(
                        block.model_copy(
                            update={"native": block.native if ours else None}
                        )
                    )
            elif not (data.stop == "interrupted" and block.call_id not in results):
                blocks.append(
                    block.model_copy(update={"native": block.native if ours else None})
                )
        # OpenAI takes an item's id only along with its reasoning
        if dropped and self.target.api == RESPONSES:
            blocks = [_without_id(b) for b in blocks]
        if not any(
            isinstance(b, ToolCallBlock)
            or (isinstance(b, TextBlock) and b.text.strip())
            for b in blocks
        ):
            return []

        answers: list[ToolTurn] = []
        for i, block in enumerate(blocks):
            if not isinstance(block, ToolCallBlock):
                continue
            call_id = self.unique(block.call_id)
            blocks[i] = block.model_copy(update={"call_id": call_id})
            result = results.get(block.call_id)
            if result is None:
                answers.append(ToolTurn(call_id, block.name, [NO_RESULT], error=True))
            else:
                content = (
                    [REFUSED]
                    if result.seq in refused
                    else self.result(result.data, result.seq)
                )
                answers.append(
                    ToolTurn(
                        call_id, block.name, content, error=result.data.status != "ok"
                    )
                )
        if answers and not self.has_tools:
            return _as_text(blocks, answers)
        return [ModelTurn(blocks), *answers]

    def thinking_stands(self, seq: int, data: AssistantData) -> bool:
        """Whether this reply's thinking still matches what comes before it."""
        if self.target.api not in (ANTHROPIC, RESPONSES):
            return True  # not tied to the history
        if seq < self.bound or self.lost or (self.seen and seq < self.images_from):
            return False
        then = takes(self.target.connection, data.model.name)
        return all((m in then) == (m in self.target.takes) for m in self.seen)

    def content(self, blocks: Sequence[SentBlock], seq: int) -> list[str | Media]:
        return [
            b.text if isinstance(b, TextBlock) else self.media(b, seq) for b in blocks
        ]

    def media(self, block: MediaBlock, seq: int) -> str | Media:
        what = "A PDF" if block.mime_type == PDF else "An image"
        self.seen.add(block.mime_type)
        if block.mime_type not in self.target.takes:
            return f"[{what} is left out: this model can't be sent it.]"
        if seq < self.images_from:
            return f"[{what} is left out: the provider rejected it.]"
        data = self.blob(block.blob)
        if data is None:
            self.lost = True
            return f"[{what} is missing from this chat.]"
        return Media(block.mime_type, data)

    def result(self, data: ToolResultData, seq: int) -> list[str | Media]:
        content = self.content(data.content, seq)
        text = [c for c in content if isinstance(c, str)]
        if sum(map(len, text)) > config.TOOL_OUTPUT_CHARS:
            content = [
                shorten("\n".join(text)),
                *(c for c in content if isinstance(c, Media)),
            ]
        return content or ["(no output)"]

    def unique(self, call_id: str) -> str:
        """An id every provider accepts, not used earlier in the request."""
        if not CALL_ID.fullmatch(call_id):
            call_id = f"call_{hashlib.sha256(call_id.encode()).hexdigest()[:32]}"
        new, n = call_id, 1
        while new in self.ids:
            n += 1
            new = f"{call_id[:60]}_{n}"
        self.ids.add(new)
        return new


def _results(rest: list[Entry]) -> dict[str, Entry]:
    """The results that follow a reply, up to the next one."""
    found: dict[str, Entry] = {}
    for entry in rest:
        if isinstance(entry.data, AssistantData):
            break
        if isinstance(entry.data, ToolResultData):
            found[entry.data.call_id] = entry
    return found


def _refused(entries: list[Entry]) -> set[int]:
    """The seqs of what a refused reply was given: none of it is sent again."""
    found: set[int] = set()
    for i, entry in enumerate(entries):
        if isinstance(entry.data, AssistantData) and entry.data.stop == "refusal":
            for earlier in reversed(entries[:i]):
                data = earlier.data
                if isinstance(data, AssistantData) and data.stop not in (
                    "error",
                    "refusal",
                ):
                    break
                if isinstance(data, (UserData, ToolResultData)):
                    found.add(earlier.seq)
    return found


def _without_id(block: ReplyBlock) -> ReplyBlock:
    if block.native is None or "id" not in block.native.data:
        return block
    data = {k: v for k, v in block.native.data.items() if k != "id"}
    return block.model_copy(
        update={"native": block.native.model_copy(update={"data": data})}
    )


def _as_text(blocks: list[ReplyBlock], answers: list[ToolTurn]) -> list[Turn]:
    """Calls and results for a request with no tools, which some providers refuse otherwise."""
    said: list[ReplyBlock] = [
        TextBlock(
            text=f"[Called {b.name} with {json.dumps(b.args, ensure_ascii=False)}]"
        )
        if isinstance(b, ToolCallBlock)
        else b
        for b in blocks
        if not isinstance(b, ThinkingBlock)
    ]
    return [
        ModelTurn(said),
        *(UserTurn([f"[Result of {a.name}]", *a.content]) for a in answers),
    ]
