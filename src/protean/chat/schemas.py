"""The neutral format of a chat: the content blocks, and what each type of entry holds, as they
are kept in chat.db (camelCase JSON). Provider adapters turn it into their own wire formats and
back; a provider's own data rides along in `native`, untouched.

A new field needs no format upgrade: a missing one reads as its default, and one this Protean
does not know is ignored. Renaming a field or changing its meaning needs one (see database.py).
"""

from typing import Annotated, Any, Literal

from pydantic import Field

from protean.core.schemas import CamelModel

# ---- content blocks --------------------------------------------------------------------------------------


class Native(CamelModel):
    """What a provider sent with a block (a signature, encrypted reasoning, an item id), to send
    back to it and to no other."""

    provider: Literal["anthropic", "openai", "google"]
    api: Literal["anthropic-messages", "openai-responses", "chat-completions", "gemini"]
    connection: str
    model: str
    redacted: bool | None = (
        None  # a thinking block the provider encrypted, with no text
    )
    data: dict[str, Any] = Field(default_factory=dict)


class TextBlock(CamelModel):
    type: Literal["text"] = "text"
    text: str
    native: Native | None = None


class ThinkingBlock(CamelModel):
    type: Literal["thinking"] = "thinking"
    text: str = ""
    native: Native


class ToolCallBlock(CamelModel):
    type: Literal["tool_call"] = "tool_call"
    call_id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    invalid_args: str | None = (
        None  # the arguments as they came, when they are not a JSON object: nothing can run
    )
    native: Native | None = None


class MediaBlock(CamelModel):
    """An image or a PDF: the bytes are in the chat's blobs folder, under their sha256."""

    type: Literal["media"] = "media"
    blob: str
    mime_type: Literal[
        "image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"
    ]


SentBlock = Annotated[TextBlock | MediaBlock, Field(discriminator="type")]
ReplyBlock = Annotated[
    TextBlock | ThinkingBlock | ToolCallBlock, Field(discriminator="type")
]


# ---- entries ---------------------------------------------------------------------------------------------


class UserData(CamelModel):
    """A message from the person (in the root's history) or from the parent (in a sub-agent's)."""

    content: list[SentBlock]
    background: bool | None = (
        None  # from a parent only: whether that call was in the background
    )


class ErrorInfo(CamelModel):
    code: str
    message: str
    native: dict[str, Any] | None = None  # the provider's status and body


class ModelRef(CamelModel):
    connection: str
    provider: str
    api: str
    name: str
    effort: str | None = None


class Usage(CamelModel):
    """Tokens of one request. `input` is the uncached part only; `reasoning` is part of `output`."""

    input: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0
    reasoning: int = 0


class Cost(CamelModel):
    usd: float | None = None  # None when the price is not known
    billing: Literal["metered", "plan"]


class Timing(CamelModel):
    started: int  # milliseconds since the epoch, as every time in a chat
    ttft_ms: int | None = None
    duration_ms: int = 0


class AssistantData(CamelModel):
    """One try at a model response; each try is its own entry."""

    attempt: int = 1
    content: list[ReplyBlock] = Field(default_factory=list)
    stop: Literal[
        "end_turn", "tool_use", "max_tokens", "refusal", "interrupted", "error"
    ]
    error: ErrorInfo | None = None
    model: ModelRef
    usage: Usage = Field(default_factory=Usage)
    cost: Cost | None = None
    timing: Timing
    request_id: str | None = None


class ToolResultData(CamelModel):
    call_id: str
    name: str
    status: Literal["ok", "error", "interrupted"]
    content: list[SentBlock] = Field(default_factory=list)
    duration_ms: int = 0
    detail: dict[str, Any] = Field(
        default_factory=dict
    )  # exitCode, or the agent, job or server it was about


class Listed(CamelModel):
    """Everything a `family` or `family_changed` message told the agent is available."""

    sub_agents: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)


HarnessKind = Literal[
    "family",
    "family_changed",
    "running",
    "fork",
    "job_done",
    "mcp_down",
    "mcp_up",
    "interrupted",
]


class HarnessData(CamelModel):
    """A message Protean added."""

    kind: HarnessKind
    content: list[TextBlock]
    listed: Listed | None = None
    about: str | None = None  # job_done: the job or instance it says the end of


CompactReason = Literal["threshold", "overflow", "manual"]


class CompactStartData(CamelModel):
    reason: CompactReason


class CompactEndData(CamelModel):
    """Both None when the compaction was stopped or cut off: the history is as it was. A summary
    with no keep_from kept nothing."""

    text: str | None = None
    keep_from: int | None = None


class SnapshotData(CamelModel):
    hash: str  # of a row of the snapshots table


class HookStartData(CamelModel):
    kind: Literal["hook_start"] = "hook_start"
    run: str  # pairs it with its end: one hook can be running more than once
    event: str
    hook: str
    wait: bool = False


class HookEndData(CamelModel):
    kind: Literal["hook_end"] = "hook_end"
    run: str
    event: str
    hook: str
    exit_code: int | None = None  # None when the time limit stopped it
    duration_ms: int = 0
    stderr: str = ""


EventData = Annotated[HookStartData | HookEndData, Field(discriminator="kind")]

EntryData = (
    UserData
    | AssistantData
    | ToolResultData
    | HarnessData
    | CompactStartData
    | CompactEndData
    | SnapshotData
    | HookStartData
    | HookEndData
)
ENTRY_TYPES: dict[type, str] = {
    UserData: "user",
    AssistantData: "assistant",
    ToolResultData: "tool_result",
    HarnessData: "harness",
    CompactStartData: "compact_start",
    CompactEndData: "compact_end",
    SnapshotData: "snapshot",
    HookStartData: "event",
    HookEndData: "event",
}


# ---- what an agent is sent --------------------------------------------------------------------------------


class ToolDef(CamelModel):
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    source: Literal["builtin", "mcp"] = "builtin"
    server: str | None = None  # MCP only, as is `original`
    original: str | None = None


class Prompt(CamelModel):
    """A row of the snapshots table: the system prompt and tools that changed, None for the other."""

    system: str | None = None
    tools: list[ToolDef] | None = None
    servers: list[str] | None = None  # with `tools`: the MCP servers that listed theirs


# ---- the rows --------------------------------------------------------------------------------------------


class Agent(CamelModel):
    name: str  # its id in the chat; "root" for the root
    template: str  # the agent of the family it was made from
    parent: str | None = None
    persistent: bool = True
    forked_from: str | None = None
    forked_seq: int | None = None  # the last entry of that agent's history it shares
    created: int
    released: int | None = None


class Chat(CamelModel):
    """A row of index.db."""

    id: str
    family: str
    title: str
    created: int
    updated: int  # when the root's latest turn ended; `created` until then
    parent_chat: str | None = None  # the chat it was branched from
    parent_seq: int | None = None
