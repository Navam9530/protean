"""One agent's runtime settings: how it calls its model and what limits it runs under. Never in
family.json, never published, never exported: they are this device's own choices for this family, kept
in `configuration/<family-id>/<agent-id>.json` (see `store.py`).

A stored file holds only what the person changed; a field left out uses the default `resolve()`
computes from the catalogue, the family's agent tree and the connection flagged default in
keys/models.json (see `protean.models.schemas.Connection`). `Effective` is `resolve()`'s answer: the
stored value where there is one, the computed default otherwise, plus `source` so the UI can say
which it is.
"""

from typing import Any, Literal

from pydantic import Field, field_validator

from protean.core.schemas import CamelModel

Effort = Literal["low", "medium", "high", "xhigh", "max"]
EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT: Effort = "medium"
DEFAULT_COMPACTION_PCT = 90.0  # of the model's window, capped by RESERVE_TOKENS below
RESERVE_TOKENS = (
    16_384  # headroom below the window that compaction never crosses (Pi's own default)
)
DEFAULT_BASH_TIMEOUT = 120  # seconds; Claude Code's, OpenCode's and FreeHand's default
DEFAULT_MCP_TIMEOUT = 120  # seconds per tool call
DEFAULT_TOOL_BUDGET_PCT = (
    10.0  # of the window, for all tool definitions (Claude Code's own mark)
)
DEFAULT_MAX_ACTIVE = 4
DEFAULT_MAX_BACKGROUND = 4


def check_hex_color(v: str) -> str:
    if not (
        len(v) == 7
        and v[0] == "#"
        and all(c in "0123456789abcdefABCDEF" for c in v[1:])
    ):
        raise ValueError("must be a colour like #rrggbb")
    return v.lower()


class AgentConfig(CamelModel):
    """What was changed for one agent on this device. Every field is optional: absent means
    "use the default". `mcp_timeouts` is by MCP server id, seconds per tool call; a server not
    listed uses `DEFAULT_MCP_TIMEOUT`."""

    connection_id: str | None = None
    model: str | None = None
    context_window: int | None = Field(
        default=None, gt=0
    )  # only read for a model the catalogue does not list
    effort: Effort | None = None
    compaction_pct: float | None = Field(default=None, gt=0, le=100)
    summarization_prompt: str | None = None
    color: str | None = None
    max_active_instances: int | None = Field(default=None, ge=1)
    max_background_instances: int | None = Field(default=None, ge=0)
    bash: bool | None = None
    bash_timeout_seconds: int | None = Field(default=None, ge=1)
    tool_budget_pct: float | None = Field(default=None, gt=0, le=100)
    mcp_timeouts: dict[str, int] = Field(default_factory=dict)

    @field_validator("color")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        return None if v is None else check_hex_color(v)

    @field_validator("summarization_prompt")
    @classmethod
    def _prompt(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("must not be blank; leave it unset to use the default")
        return v

    @field_validator("mcp_timeouts")
    @classmethod
    def _mcp_timeouts(cls, v: dict[str, int]) -> dict[str, int]:
        for seconds in v.values():
            if seconds < 1:
                raise ValueError("a timeout must be at least 1 second")
        return v


Source = Literal["stored", "default"]


class Resolved(CamelModel):
    """One resolved value: what it is, and whether it is the person's own or a computed default."""

    value: Any
    source: Source


class Effective(CamelModel):
    """`AgentConfig` resolved to real values, so the UI never computes a default itself. `bash_locked`
    says why `bash` cannot be turned off right now (the agent has skills): the UI disables the
    control and shows why instead of letting an edit be silently overruled."""

    connection_id: Resolved
    model: Resolved
    context_window: Resolved
    effort: (
        Resolved | None
    )  # None: the model is not a reasoning model, so there is nothing to choose
    compaction_pct: Resolved
    compaction_tokens: (
        int | None
    )  # the window resolved to tokens, for display; None with no known window
    summarization_prompt: Resolved
    color: Resolved
    max_active_instances: Resolved
    max_background_instances: Resolved
    bash: Resolved
    bash_locked: str | None  # why `bash` cannot be turned off, or None
    bash_timeout_seconds: Resolved
    tool_budget_pct: Resolved
    tool_budget_tokens: int | None  # that share of the window, in tokens
    mcp_timeouts: dict[str, int]
    known_model: bool  # the catalogue lists `model`, so its context window is known
    model_deprecated: bool  # the catalogue says its provider is retiring `model`


DEFAULT_INFO = "Never published: this is a setting of your own device, for this agent in this family."
