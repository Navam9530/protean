"""One request to a model and what comes back, the same for every provider.

history.py builds a `Request` from a chat. An adapter (claude.py, responses.py, completions.py,
gemini.py) turns it into its provider's call, and the provider's stream into the events here.
generate.py retries and records each try.
"""

import email.utils
import json
import re
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from protean.chat.schemas import ModelRef, Native, ReplyBlock, ToolDef, Usage
from protean.providers import catalogue
from protean.providers.schemas import NAMES, ApiKey, Connection

Api = Literal["anthropic-messages", "openai-responses", "chat-completions", "gemini"]
ANTHROPIC: Api = "anthropic-messages"
RESPONSES: Api = "openai-responses"
COMPLETIONS: Api = "chat-completions"
GEMINI: Api = "gemini"

Stop = Literal["end_turn", "tool_use", "max_tokens", "refusal"]

IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
PDF = "application/pdf"


def base_url(connection: Connection) -> str | None:
    """A compatible service's address, only an OpenAI key can have one."""
    credential = connection.credential
    return credential.base_url if isinstance(credential, ApiKey) else None


def takes(connection: Connection, model: str) -> frozenset[str]:
    """The images and documents `model` can be sent: what the catalogue says it takes. A provider's
    own model that is not listed (a newer one) takes images and PDFs; a compatible service's none."""
    if base_url(connection):
        return frozenset()
    known = catalogue.find(connection.provider, model)
    inputs = known.modalities.input if known else ["image", "pdf"]
    found = set(IMAGE_TYPES if "image" in inputs else ()) | (
        {PDF} if "pdf" in inputs else set()
    )
    if connection.provider == "google":
        found.discard("image/gif")
    return frozenset(found)


@dataclass(frozen=True)
class Target:
    """The model a request goes to."""

    connection: Connection
    model: str
    effort: str | None = None

    @property
    def provider(self):
        return self.connection.provider

    @property
    def base_url(self) -> str | None:
        return base_url(self.connection)

    @property
    def api(self) -> Api:
        if self.provider == "anthropic":
            return ANTHROPIC
        if self.provider == "google":
            return GEMINI
        return COMPLETIONS if self.base_url else RESPONSES

    @property
    def title(self) -> str:
        """Who a message to the person says it is."""
        return self.connection.label if self.base_url else NAMES[self.provider]

    @property
    def info(self) -> catalogue.Model | None:
        """What the catalogue says, None for a model or a service it does not list."""
        return None if self.base_url else catalogue.find(self.provider, self.model)

    @property
    def reasons(self) -> bool:
        return self.info is None or self.info.reasoning

    @property
    def takes(self) -> frozenset[str]:
        return takes(self.connection, self.model)

    def ref(self) -> ModelRef:
        return ModelRef(
            connection=self.connection.id,
            provider=self.provider,
            api=self.api,
            name=self.model,
            effort=self.effort if self.reasons else None,
        )

    def native(self, data: dict[str, Any], *, redacted: bool | None = None) -> Native:
        """What to keep with a block of this model's reply, to send it back."""
        return Native(
            provider=self.provider,
            api=self.api,
            connection=self.connection.id,
            model=self.model,
            redacted=redacted,
            data=data,
        )

    def made(self, native: Native | None) -> bool:
        """Whether a block's provider data may go back in a request to this target."""
        return (
            native is not None
            and native.provider == self.provider
            and native.api == self.api
            and native.connection == self.connection.id
        )


# ---- what a request holds --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Media:
    mime_type: str
    data: bytes


@dataclass(frozen=True)
class UserTurn:
    content: list[str | Media]


@dataclass(frozen=True)
class Notice:
    """A short message of Protean's own, sent with more weight than a user's where the model has a way."""

    text: str
    kind: str


@dataclass(frozen=True)
class ModelTurn:
    blocks: list[ReplyBlock]  # `native` only where it may go back


@dataclass(frozen=True)
class ToolTurn:
    call_id: str
    name: str
    content: list[str | Media]
    error: bool = False


Turn = UserTurn | Notice | ModelTurn | ToolTurn


def tagged(notice: Notice) -> str:
    """A notice as part of a user message, for a model that has nothing better for it."""
    return f"<{notice.kind}>\n{notice.text}\n</{notice.kind}>"


@dataclass(frozen=True)
class Request:
    target: Target
    system: str
    tools: list[ToolDef]
    turns: list[Turn]
    cache_key: str  # the same for every request of one agent instance
    without: frozenset[str] = (
        frozenset()
    )  # what this model refused: "effort", "summary", "thinking"


# ---- what comes back -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TextDelta:
    index: int  # of the block in the reply
    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    index: int
    text: str


@dataclass(frozen=True)
class ToolStart:
    index: int
    call_id: str
    name: str


@dataclass(frozen=True)
class ToolDelta:
    index: int
    text: str  # a piece of the arguments' JSON


@dataclass(frozen=True)
class Block:
    """A block of the reply, complete."""

    index: int
    block: ReplyBlock


@dataclass(frozen=True)
class UsageSeen:
    usage: Usage


@dataclass(frozen=True)
class Stopped:
    """The end of a reply: the last event."""

    stop: Stop
    request_id: str | None = None


Event = TextDelta | ThinkingDelta | ToolStart | ToolDelta | Block | UsageSeen | Stopped


def arguments(raw: str) -> tuple[dict[str, Any], str | None]:
    """A tool call's arguments, and the text itself when it is not a JSON object."""
    try:
        value = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {}, raw
    return (value, None) if isinstance(value, dict) else ({}, raw)


# ---- errors ----------------------------------------------------------------------------------------------


class ProviderError(Exception):
    """A try that gave no reply. `code` says what kind (`context_overflow`, `rate_limit`, `auth`,
    `rejected_thinking` and so on); `message` is for the person."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
        native: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after
        self.native = native
        self.request_id = request_id


_OVERFLOW = re.compile(
    r"prompt is too long|context.?window|context_length_exceeded|maximum context length"
    r"|context limit|token count.{0,40}exceeds|reduce the length|input is too long"
    r"|request_too_large|request too large"
)
_REJECTED = tuple(  # what a 400 says it did not accept, the most specific first
    (code, re.compile(pattern))
    for code, pattern in (
        ("rejected_summary", r"reasoning\.summary|reasoning summar"),
        (
            "rejected_thinking",
            (
                r"signature|thinking block|redacted_thinking|thought.?signature|reasoning_content"
                r"|encrypted.content|required 'reasoning' item|expected `?thinking"
            ),
        ),
        (
            "rejected_effort",
            (
                r"effort|thinking.?level|thinking.?budget|budget_tokens|does not support thinking"
                r"|thinking is not supported|reasoning is not supported|'reasoning'"
            ),
        ),
        ("rejected_images", r"image|media.?type|\bpdf\b|\.document\.|input_file"),
    )
)
_SAYS = {  # codes whose own words are not enough
    "subscription_sharing_usage_limit_exceeded": (
        "Your ChatGPT plan's usage limit is reached. See chatgpt.com/settings/usage."
    ),
    "subscription_sharing_user_not_eligible": (
        "This ChatGPT account cannot use its plan here."
    ),
}


def _kind(status: int | None, code: str, text: str) -> tuple[str, bool]:
    """(what kind of failure, whether to try again)."""
    if (
        code
        in (
            "insufficient_quota",
            "billing_error",
            "subscription_sharing_usage_limit_exceeded",
        )
        or status == 402
    ):
        return "usage_limit", False
    if code == "subscription_sharing_user_not_eligible":
        return "not_eligible", False
    if status == 413 or _OVERFLOW.search(text):
        return "context_overflow", False
    if code == "invalid_request_error" and status in (None, 200):
        status = 400  # sent inside a stream
    if status in (400, 422):
        if "api key" in text:
            return "auth", False
        for kind, pattern in _REJECTED:
            if pattern.search(text):
                return kind, True
        return "invalid_request", False
    if status == 401 or code == "authentication_error":
        return "auth", False
    if status == 403 or code == "permission_error":
        return "permission", False
    if status == 404 or code == "not_found_error":
        return "not_found", False
    if status == 429 or code in ("rate_limit_error", "rate_limit_exceeded"):
        return "rate_limit", True
    if status == 529 or code == "overloaded_error":
        return "overloaded", True
    if status in (408, 409) or code == "timeout_error":
        return "timeout", True
    if status is None or status == 200 or status >= 500:
        return "server", True  # an error sent inside a stream has no status of its own
    return "invalid_request", False


def retry_after(headers: Mapping[str, str] | None) -> float | None:
    """Seconds the provider asks to wait, from `retry-after-ms` or `retry-after`."""
    if not headers:
        return None
    try:
        if value := headers.get("retry-after-ms"):
            return float(value) / 1000
        if value := headers.get("retry-after"):
            try:
                return float(value)
            except ValueError:
                return (
                    email.utils.parsedate_to_datetime(value).timestamp() - time.time()
                )
    except ValueError, TypeError:
        pass
    return None


def failure(
    title: str,
    *,
    status: int | None = None,
    code: str | None = None,
    message: str | None = None,
    body: Any = None,
    wait: float | None = None,
    request_id: str | None = None,
) -> ProviderError:
    """What a provider answered, as a ProviderError. `title` is who said it, for the message."""
    code = code or ""
    kind, again = _kind(status, code, f"{message or ''} {code}".lower())
    said = _SAYS.get(code) or f"{title}: {message or f'HTTP {status}'}"
    if body is not None and len(text := json.dumps(body, default=str)) > 10_000:
        body = text[:10_000]
    return ProviderError(
        kind,
        said[:1000],
        retryable=again,
        retry_after=wait,
        native={"status": status, "code": code or None, "body": body},
        request_id=request_id,
    )


def unreachable(title: str) -> ProviderError:
    return ProviderError("network", f"Could not reach {title}.", retryable=True)


def cut_off(title: str) -> ProviderError:
    return ProviderError("network", f"{title}'s reply ended early.", retryable=True)


def api_key(connection: Connection) -> str:
    if not isinstance(connection.credential, ApiKey):
        raise ProviderError("auth", f"{connection.label} has no API key.")
    return connection.credential.key


# ---- adapters --------------------------------------------------------------------------------------------


class Adapter(ABC):
    @abstractmethod
    def stream(self, request: Request) -> AsyncIterator[Event]:
        """The reply as it comes; `Stopped` is its last event. Raises ProviderError."""


def adapter_for(target: Target) -> Adapter:
    """The adapter of the target's API. Its SDK is loaded now, the first time it is needed."""
    if target.api == ANTHROPIC:
        from protean.providers.claude import Claude

        return Claude()
    if target.api == RESPONSES:
        from protean.providers.responses import Responses

        return Responses()
    if target.api == COMPLETIONS:
        from protean.providers.completions import Completions

        return Completions()
    from protean.providers.gemini import Gemini

    return Gemini()
