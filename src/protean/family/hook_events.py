"""The 12 agent events a family's hooks can listen to, and the JSON each one carries.

A hook's command gets one of these as JSON on stdin; what it prints is ignored. The models are
the single definition of the keys: a harness must provide every key listed here and may add
keys or values (hence `extra="allow"`); a script ignores keys it does not know.

Every End event repeats the keys of its Start event (so each End subclasses its Start) and adds
its own, and every End carries `durationMs`. Nothing here holds a secret value, and media is
always a file path.
"""

from typing import Literal

from pydantic import ConfigDict, Field

from protean.core.schemas import CamelModel


class Model(CamelModel):
    provider: str
    name: str


class Attachment(CamelModel):
    mime_type: str
    path: str


class Input(CamelModel):
    text: str
    attachments: list[Attachment] = Field(default_factory=list)


class Output(CamelModel):
    text: str
    media: list[Attachment] = Field(default_factory=list)


class Usage(CamelModel):
    input_tokens: int
    output_tokens: int
    cached_tokens: int | None = None  # None: the provider does not say
    cost: float | None = None  # None: the price is unknown


class Tool(CamelModel):
    source: Literal[
        "mcp", "family", "harness"
    ]  # family: a sub-agent (skills are not tools)
    name: str
    mcp_id: str | None = None  # only for source "mcp"


class _Event(CamelModel):
    """The envelope. `turn_id` is absent on agentStart and agentEnd, and on a compaction that
    happens outside a turn."""

    model_config = ConfigDict(extra="allow")

    chat_id: str
    agent_id: str
    turn_id: str | None = None
    event: str  # the name below, as the key of EVENTS


class AgentStart(_Event):
    """An instance of the agent was created: spawned or forked by its parent, or, for the root,
    the chat started. `resumed`: it is brought back, not new (the chat was stopped or Protean
    was closed, and it is continued)."""

    resumed: bool


class AgentEnd(AgentStart):
    """The instance is gone: its parent released it (`released`), the chat was stopped
    (`stopped`) or Protean was closed (`appClosed`)."""

    reason: Literal["released", "stopped", "appClosed"]
    duration_ms: int


class TurnStart(_Event):
    model: Model
    input: Input


class TurnEnd(TurnStart):
    reason: Literal["naturalEnd", "maxTokens", "providerStop", "interrupted", "failed"]
    error: str | None = None
    usage: Usage
    duration_ms: int


class TextStart(_Event):
    thinking: bool


class TextEnd(TextStart):
    text: str
    completed: bool  # False: cut off
    duration_ms: int


class MediaStart(_Event):
    id: str
    mime_type: str
    direction: Literal["input", "output"]


class MediaEnd(MediaStart):
    path: str
    size_bytes: int
    completed: bool
    duration_ms: int


class PreToolUse(_Event):
    id: str
    tool: Tool
    input: dict


class PostToolUse(PreToolUse):
    success: bool
    output: Output
    error: str | None = None
    duration_ms: int


class PreCompact(_Event):
    reason: Literal["automatic", "manual"]
    tokens_before: int


class PostCompact(PreCompact):
    tokens_after: int
    success: bool
    error: str | None = None
    duration_ms: int


EVENTS: dict[str, type[_Event]] = {
    "agentStart": AgentStart,
    "agentEnd": AgentEnd,
    "turnStart": TurnStart,
    "turnEnd": TurnEnd,
    "textStart": TextStart,
    "textEnd": TextEnd,
    "mediaStart": MediaStart,
    "mediaEnd": MediaEnd,
    "preToolUse": PreToolUse,
    "postToolUse": PostToolUse,
    "preCompact": PreCompact,
    "postCompact": PostCompact,
}
EVENT_NAMES = tuple(EVENTS)
