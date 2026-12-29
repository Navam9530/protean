"""Claude, through the Messages API.

Thinking: models from 4.6 decide themselves how much to think (`adaptive`) and take an effort;
older ones take a token budget. Three breakpoints cache the request: the tools, the system prompt
and the last message (5 minutes).
"""

import base64
import re
from collections.abc import AsyncIterator
from typing import Any

import anthropic
import httpx2

from protean import config
from protean.chat.schemas import (
    ReplyBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    Usage,
)
from protean.providers import clients
from protean.providers.adapter import (
    PDF,
    Adapter,
    Block,
    Event,
    Media,
    ModelTurn,
    Notice,
    ProviderError,
    Request,
    Stop,
    Stopped,
    Target,
    TextDelta,
    ThinkingDelta,
    ToolDelta,
    ToolStart,
    ToolTurn,
    UsageSeen,
    UserTurn,
    api_key,
    arguments,
    cut_off,
    failure,
    retry_after,
    tagged,
    unreachable,
)

TITLE = "Anthropic"
STOPS: dict[str, Stop] = {
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "pause_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "refusal": "refusal",
}
CACHE = {"type": "ephemeral"}
BUDGETS = {  # thinking tokens for an effort, on a model without adaptive thinking
    "low": 2048,
    "medium": 8192,
    "high": 16384,
    "xhigh": 24576,
    "max": 31999,
}
_VERSION = re.compile(r"claude-(?:[a-z]+-)?(\d+)(?:-(\d{1,2}))?(?:-|$)")


def version(model: str) -> tuple[int, int]:
    """(major, minor) from the model's name; a name that says none counts as new."""
    found = _VERSION.match(model)
    return (int(found[1]), int(found[2] or 0)) if found else (99, 0)


def takes_system_messages(model: str) -> bool:
    """Whether a `system` message may stand in the middle of the history (4.8 on, not Sonnet 5)."""
    return version(model) >= (4, 8) and not (
        model.startswith("claude-sonnet-") and version(model) == (5, 0)
    )


class Claude(Adapter):
    async def stream(self, request: Request) -> AsyncIterator[Event]:
        target = request.target
        client = clients.anthropic(api_key(target.connection))
        try:
            async with client.messages.stream(**params(request)) as stream:
                inputs: dict[int, str] = {}  # each call's arguments as they arrive
                async for event in stream:
                    match event.type:
                        case "message_start":
                            yield UsageSeen(_usage(event.message.usage))
                        case "content_block_start" if (
                            event.content_block.type == "tool_use"
                        ):
                            inputs[event.index] = ""
                            block = event.content_block
                            yield ToolStart(event.index, block.id, block.name)
                        case "content_block_delta":
                            delta = event.delta
                            if delta.type == "text_delta":
                                yield TextDelta(event.index, delta.text)
                            elif delta.type == "thinking_delta" and delta.thinking:
                                yield ThinkingDelta(event.index, delta.thinking)
                            elif delta.type == "input_json_delta":
                                inputs[event.index] += delta.partial_json
                                yield ToolDelta(event.index, delta.partial_json)
                        case "content_block_stop":
                            made = _block(
                                target, event.content_block, inputs.get(event.index)
                            )
                            if made:
                                yield Block(event.index, made)
                final = await stream.get_final_message()
                request_id = stream.request_id
        except anthropic.APIStatusError as exc:
            raise failure(
                TITLE,
                status=exc.status_code,
                code=exc.type,
                message=_message(exc),
                body=exc.body,
                wait=retry_after(exc.response.headers),
                request_id=exc.request_id,
            ) from exc
        except anthropic.APIConnectionError, httpx2.HTTPError:
            raise unreachable(TITLE) from None
        except ValueError as exc:  # arguments the SDK could not read at all
            raise ProviderError(
                "bad_response", "Claude's reply could not be read.", retryable=True
            ) from exc
        if final.stop_reason is None:
            raise cut_off(TITLE)
        if final.stop_reason == "schema_enforcement_failed":
            raise ProviderError(
                "bad_response", "Claude's reply was not valid.", retryable=True
            )
        yield UsageSeen(_usage(final.usage))
        yield Stopped(STOPS.get(final.stop_reason, "end_turn"), request_id)


def _message(exc: anthropic.APIStatusError) -> str:
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error")
    return (error.get("message") if isinstance(error, dict) else None) or exc.message


def _usage(usage: Any) -> Usage:
    details = getattr(usage, "output_tokens_details", None)
    return Usage(
        input=usage.input_tokens or 0,
        cache_read=usage.cache_read_input_tokens or 0,
        cache_write=usage.cache_creation_input_tokens or 0,
        output=usage.output_tokens or 0,
        reasoning=details.thinking_tokens if details else 0,
    )


def _block(target: Target, block: Any, raw: str | None) -> ReplyBlock | None:
    match block.type:
        case "text":
            return TextBlock(text=block.text)
        case "thinking":
            native = target.native({"signature": block.signature})
            return ThinkingBlock(text=block.thinking, native=native)
        case "redacted_thinking":
            return ThinkingBlock(
                native=target.native({"data": block.data}, redacted=True)
            )
        case "tool_use":
            given = block.input if isinstance(block.input, dict) else {}
            args, invalid = arguments(raw) if raw else (given, None)
            return ToolCallBlock(
                call_id=block.id, name=block.name, args=args, invalid_args=invalid
            )
    return None


# ---- the request -----------------------------------------------------------------------------------------


def params(request: Request) -> dict[str, Any]:
    target = request.target
    out: dict[str, Any] = {
        "model": target.model,
        "max_tokens": target.info.limit.output
        if target.info
        else config.UNKNOWN_MODEL_OUTPUT,
        "messages": messages(request),
    }
    if request.system:
        out["system"] = [
            {"type": "text", "text": request.system, "cache_control": CACHE}
        ]
    if request.tools:
        tools = [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
                "eager_input_streaming": True,  # long arguments show as they are written
            }
            for t in request.tools
        ]
        tools[-1]["cache_control"] = CACHE
        out["tools"] = tools
    if target.reasons:
        without = request.without
        if version(target.model) >= (4, 6):
            out["thinking"] = {"type": "adaptive", "display": "summarized"}
            if target.effort and "effort" not in without:
                out["output_config"] = {"effort": target.effort}
        elif "thinking" not in without and "effort" not in without:
            budget = BUDGETS[target.effort or config.DEFAULT_EFFORT]
            out["thinking"] = {"type": "enabled", "budget_tokens": budget}
    return out


def messages(request: Request) -> list[dict[str, Any]]:
    system_ok = takes_system_messages(request.target.model)
    out: list[dict[str, Any]] = []

    def add(role: str, *blocks: dict[str, Any]) -> None:
        if (
            out and out[-1]["role"] == role
        ):  # Claude reads neighbours of one role as one message
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    turns = request.turns
    for i, turn in enumerate(turns):
        match turn:
            case UserTurn(content=content):
                add("user", *(_part(c) for c in content))
            case ToolTurn():
                result = {
                    "type": "tool_result",
                    "tool_use_id": turn.call_id,
                    "content": [_part(c) for c in turn.content],
                    "is_error": turn.error,
                }
                add("user", result)
            case ModelTurn(blocks=blocks):
                add("assistant", *(_reply_part(b) for b in blocks))
            case Notice():
                # a system message must follow a user's and be followed by a reply, or nothing
                followed = turns[i + 1] if i + 1 < len(turns) else None
                after_user = bool(out) and out[-1]["role"] == "user"
                if system_ok and after_user and isinstance(followed, ModelTurn | None):
                    out.append({"role": "system", "content": turn.text})
                else:
                    add("user", {"type": "text", "text": tagged(turn)})
    for message in reversed(out):
        if message["role"] != "system":
            message["content"][-1] = {**message["content"][-1], "cache_control": CACHE}
            break
    return out


def _part(item: str | Media) -> dict[str, Any]:
    if isinstance(item, str):
        return {
            "type": "text",
            "text": item or "(empty)",
        }  # Claude refuses an empty text
    data = base64.b64encode(item.data).decode()
    source = {"type": "base64", "media_type": item.mime_type, "data": data}
    return {"type": "document" if item.mime_type == PDF else "image", "source": source}


def _reply_part(block: ReplyBlock) -> dict[str, Any]:
    match block:
        case ThinkingBlock(native=native) if native.redacted:
            return {"type": "redacted_thinking", "data": native.data["data"]}
        case ThinkingBlock(text=text, native=native):
            return {
                "type": "thinking",
                "thinking": text,
                "signature": native.data["signature"],
            }
        case TextBlock(text=text):
            return {"type": "text", "text": text}
        case ToolCallBlock():
            return {
                "type": "tool_use",
                "id": block.call_id,
                "name": block.name,
                "input": block.args,
            }
