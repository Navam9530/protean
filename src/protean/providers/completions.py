"""Chat Completions, for a service that speaks it: an OpenAI key with a base URL. The services name
and take reasoning differently; the ones known are told apart by their address (`service`). Any
other is sent nothing about reasoning, which it might refuse."""

import base64
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx2
import openai

from protean.chat.schemas import TextBlock, ThinkingBlock, ToolCallBlock, Usage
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
    tagged,
    unreachable,
)
from protean.providers.responses import status_failure

STOPS: dict[str, Stop] = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "max_tokens",
    "content_filter": "refusal",
}
SERVICES = {
    "deepseek": "deepseek.com",
    "openrouter": "openrouter.ai",
    "groq": "groq.com",
}
OLLAMA_PORT = 11434


def service(base_url: str) -> str | None:
    parts = urlsplit(base_url)
    host = parts.hostname or ""
    for name, domain in SERVICES.items():
        if host == domain or host.endswith(f".{domain}"):
            return name
    return "ollama" if parts.port == OLLAMA_PORT else None


class Completions(Adapter):
    async def stream(self, request: Request) -> AsyncIterator[Event]:
        target = request.target
        client = clients.openai(api_key(target.connection), target.base_url)
        reading = _Reading(target)
        try:
            stream = await client.chat.completions.create(
                **params(request), stream=True
            )
            reading.request_id = stream.response.headers.get("x-request-id")
            async with stream:
                async for chunk in stream:
                    for event in reading.chunk(chunk):
                        yield event
        except openai.APIStatusError as exc:
            raise status_failure(target.title, exc) from exc
        except openai.APIConnectionError, httpx2.HTTPError:
            raise unreachable(target.title) from None
        except openai.APIError as exc:  # an error sent inside the stream
            raise failure(
                target.title, code=exc.code, message=exc.message, body=exc.body
            ) from exc
        for event in reading.finish():
            yield event


@dataclass
class _Reading:
    """The reply as it streams: one thinking block, one text block, then the calls."""

    target: Target
    request_id: str | None = None
    finish_reason: str | None = None
    thinking: str = ""
    thinking_field: str | None = None
    details: list[dict[str, Any]] = field(default_factory=list)  # OpenRouter's
    text: str = ""
    calls: dict[int, dict[str, str]] = field(default_factory=dict)

    def chunk(self, chunk: Any) -> Iterator[Event]:
        self.request_id = self.request_id or chunk.id
        if chunk.usage:
            yield UsageSeen(_usage(chunk.usage))
        if not chunk.choices:
            return
        choice = chunk.choices[0]
        delta = choice.delta
        extra = delta.model_extra or {}
        said = None
        for name in ("reasoning_content", "reasoning"):
            if isinstance(extra.get(name), str) and extra[name]:
                self.thinking_field, said = name, extra[name]
                break
        for detail in extra.get("reasoning_details") or []:
            self._detail(detail)
            said = said or detail.get("text") or detail.get("summary")
        if said:
            self.thinking += said
            yield ThinkingDelta(0, said)
        if text := delta.content or delta.refusal:
            self.text += text
            yield TextDelta(1, text)
        for call in delta.tool_calls or []:
            held = self.calls.get(call.index)
            if held is None:
                call_id = call.id or f"call_{uuid.uuid4().hex}"
                held = self.calls[call.index] = {
                    "id": call_id,
                    "name": "",
                    "arguments": "",
                }
            function = call.function
            if function and function.name and not held["name"]:
                held["name"] = function.name
                yield ToolStart(2 + call.index, held["id"], function.name)
            if function and function.arguments:
                held["arguments"] += function.arguments
                yield ToolDelta(2 + call.index, function.arguments)
        if choice.finish_reason:
            self.finish_reason = choice.finish_reason

    def _detail(self, detail: dict[str, Any]) -> None:
        """Join the pieces of one reasoning detail, as it is to be sent back."""
        last = self.details[-1] if self.details else None
        same = last and all(last.get(k) == detail.get(k) for k in ("index", "type"))
        if not same:
            self.details.append(dict(detail))
            return
        for key, value in detail.items():
            if key in ("text", "summary", "data"):
                last[key] = (last.get(key) or "") + (value or "")
            elif value is not None:
                last[key] = value

    def finish(self) -> Iterator[Event]:
        if self.finish_reason is None:
            raise cut_off(self.target.title)
        if self.finish_reason == "error":
            message = f"{self.target.title} could not finish its reply."
            raise ProviderError("server", message, retryable=True)
        if self.thinking or self.details:
            data: dict[str, Any] = {"field": self.thinking_field}
            if self.details:
                data["details"] = self.details
            yield Block(
                0, ThinkingBlock(text=self.thinking, native=self.target.native(data))
            )
        if self.text:
            yield Block(1, TextBlock(text=self.text))
        for index, call in sorted(self.calls.items()):
            args, invalid = arguments(call["arguments"])
            native = self.target.native({"arguments": call["arguments"]})
            yield Block(
                2 + index,
                ToolCallBlock(
                    call_id=call["id"],
                    name=call["name"],
                    args=args,
                    invalid_args=invalid,
                    native=native,
                ),
            )
        yield Stopped(STOPS.get(self.finish_reason, "end_turn"), self.request_id)


def _usage(usage: Any) -> Usage:
    prompt = usage.prompt_tokens or 0
    details = usage.prompt_tokens_details
    cached = (details.cached_tokens if details else None) or (
        usage.model_extra or {}
    ).get("prompt_cache_hit_tokens")
    spent = usage.completion_tokens_details
    return Usage(
        input=prompt - (cached or 0),
        cache_read=cached or 0,
        output=usage.completion_tokens or 0,
        reasoning=(spent.reasoning_tokens if spent else None) or 0,
    )


# ---- the request -----------------------------------------------------------------------------------------


def params(request: Request) -> dict[str, Any]:
    target = request.target
    known = service(target.base_url or "")
    out: dict[str, Any] = {
        "model": target.model,
        "messages": messages(request, known),
        "stream_options": {"include_usage": True},
    }
    if request.tools:
        out["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                },
            }
            for t in request.tools
        ]
    effort = (
        target.effort if target.reasons and "effort" not in request.without else None
    )
    top = "high" if effort in ("xhigh", "max") else effort
    if known == "deepseek" and "thinking" in request.without:
        out["extra_body"] = {"thinking": {"type": "disabled"}}
    elif effort and known == "deepseek":
        out["reasoning_effort"] = effort
    elif effort and known == "openrouter":
        out["extra_body"] = {"reasoning": {"effort": effort}}
    elif effort and (
        known == "ollama" or (known == "groq" and "gpt-oss" in target.model)
    ):
        out["reasoning_effort"] = top
    return out


def messages(request: Request, known: str | None) -> list[dict[str, Any]]:
    # DeepSeek wants the reasoning of every earlier reply back when there are tools
    deepseek = (
        known == "deepseek"
        and bool(request.tools)
        and "thinking" not in request.without
    )
    out: list[dict[str, Any]] = (
        [{"role": "system", "content": request.system}] if request.system else []
    )
    images: list[Media] = []  # of tool results, which cannot hold them: sent after them

    def user(content: list[str | Media]) -> None:
        parts = [_part(c) for c in content]
        if out and out[-1]["role"] == "user":
            out[-1]["content"].extend(parts)
        else:
            out.append({"role": "user", "content": parts})

    def flush() -> None:
        if images:
            user(["[The images of the tool results above.]", *images])
            images.clear()

    for turn in request.turns:
        if not isinstance(turn, ToolTurn):
            flush()
        match turn:
            case UserTurn(content=content):
                user(content)
            case Notice():
                user([tagged(turn)])
            case ModelTurn():
                out.append(_reply(turn, known, deepseek))
            case ToolTurn():
                text = "\n".join(c for c in turn.content if isinstance(c, str))
                images.extend(c for c in turn.content if isinstance(c, Media))
                out.append(
                    {"role": "tool", "tool_call_id": turn.call_id, "content": text}
                )
    flush()
    for message in out:  # plain text as a string, which every service takes
        if message["role"] == "user" and all(
            p["type"] == "text" for p in message["content"]
        ):
            message["content"] = "\n\n".join(p["text"] for p in message["content"])
    return out


def _part(item: str | Media) -> dict[str, Any]:
    if isinstance(item, str):
        return {"type": "text", "text": item}
    url = f"data:{item.mime_type};base64,{base64.b64encode(item.data).decode()}"
    if item.mime_type == PDF:
        return {"type": "file", "file": {"filename": "document.pdf", "file_data": url}}
    return {"type": "image_url", "image_url": {"url": url}}


def _reply(turn: ModelTurn, known: str | None, deepseek: bool) -> dict[str, Any]:
    text = "".join(b.text for b in turn.blocks if isinstance(b, TextBlock))
    thinking = [b for b in turn.blocks if isinstance(b, ThinkingBlock)]
    calls = [b for b in turn.blocks if isinstance(b, ToolCallBlock)]
    out: dict[str, Any] = {"role": "assistant"}
    if text:
        out["content"] = text
    if calls:
        out["tool_calls"] = [
            {
                "id": c.call_id,
                "type": "function",
                "function": {
                    "name": c.name,
                    "arguments": (c.native.data.get("arguments") if c.native else None)
                    or json.dumps(c.args, ensure_ascii=False),
                },
            }
            for c in calls
        ]
    if deepseek:
        out["reasoning_content"] = "".join(b.text for b in thinking)
    elif known == "openrouter" and (
        details := [d for b in thinking for d in b.native.data.get("details", [])]
    ):
        out["reasoning_details"] = details
    return out
