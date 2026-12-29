"""OpenAI's Responses API, for API keys and ChatGPT sign-ins.

OpenAI is asked to keep nothing (`store` off), so each request carries the whole history, with the
model's reasoning encrypted. A sign-in's tokens allow only this API, and not the settings Protean
leaves unset here anyway.
"""

import base64
import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import httpx2
import openai

from protean.chat.schemas import (
    ReplyBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    Usage,
)
from protean.core.errors import OPENAI_UNREACHABLE, AppError
from protean.providers import chatgpt, clients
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
    Turn,
    UsageSeen,
    UserTurn,
    arguments,
    cut_off,
    failure,
    retry_after,
    unreachable,
)
from protean.providers.schemas import ApiKey, Connection


class Responses(Adapter):
    async def stream(self, request: Request) -> AsyncIterator[Event]:
        target = request.target
        client = clients.openai(await _key(target.connection))
        reading = _Reading(target)
        try:
            stream = await client.responses.create(**params(request), stream=True)
            request_id = stream.response.headers.get("x-request-id")
            async with stream:
                async for event in stream:
                    for out in reading.events(event):
                        yield out
        except openai.APIStatusError as exc:
            raise status_failure(target.title, exc) from exc
        except openai.APIConnectionError, httpx2.HTTPError:
            raise unreachable(target.title) from None
        except openai.APIError as exc:  # an error sent inside the stream
            raise failure(
                target.title, code=exc.code, message=exc.message, body=exc.body
            ) from exc
        if reading.stop is None:
            raise cut_off(target.title)
        yield Stopped(reading.stop, request_id)


def status_failure(title: str, exc: openai.APIStatusError) -> ProviderError:
    """An HTTP error of the OpenAI SDK (also used for compatible services)."""
    body = exc.body if isinstance(exc.body, dict) else {}
    message = body.get("message") or exc.message
    if param := body.get("param"):
        message = f"{message} ({param})"
    return failure(
        title,
        status=exc.status_code,
        code=exc.code,
        message=message,
        body=exc.body,
        wait=retry_after(exc.response.headers),
        request_id=exc.request_id,
    )


async def _key(connection: Connection) -> str:
    credential = connection.credential
    if isinstance(credential, ApiKey):
        return credential.key
    try:
        return await chatgpt.access_token(connection.id)
    except AppError as exc:
        offline = exc.code == OPENAI_UNREACHABLE
        kind = "network" if offline else "auth"
        raise ProviderError(kind, exc.message, retryable=offline) from None


@dataclass
class _Reading:
    target: Target
    stop: Stop | None = None

    def events(self, event: Any) -> Iterator[Event]:
        match event.type:
            case "response.output_item.added" if event.item.type == "function_call":
                yield ToolStart(event.output_index, event.item.call_id, event.item.name)
            case "response.output_text.delta" | "response.refusal.delta":
                yield TextDelta(event.output_index, event.delta)
            case "response.reasoning_summary_part.added" if event.summary_index:
                yield ThinkingDelta(event.output_index, "\n\n")
            case (
                "response.reasoning_summary_text.delta"
                | "response.reasoning_text.delta"
            ):
                yield ThinkingDelta(event.output_index, event.delta)
            case "response.function_call_arguments.delta":
                yield ToolDelta(event.output_index, event.delta)
            case "response.output_item.done":
                if made := _block(self.target, event.item):
                    yield Block(event.output_index, made)
            case "response.completed" | "response.incomplete":
                if event.response.usage:
                    yield UsageSeen(_usage(event.response.usage))
                self.stop = self._stop(event)
            case "response.failed":
                error = event.response.error
                raise failure(
                    self.target.title,
                    code=error.code if error else None,
                    message=error.message if error else None,
                )
            case "error":
                raise failure(self.target.title, code=event.code, message=event.message)

    def _stop(self, event: Any) -> Stop:
        if event.type == "response.completed":
            return "end_turn"
        details = event.response.incomplete_details
        reason = details.reason if details else None
        if reason == "max_output_tokens":
            return "max_tokens"
        if reason == "content_filter":
            return "refusal"
        raise ProviderError(
            "bad_response",
            f"{self.target.title} stopped early: {reason}.",
            retryable=True,
        )


def _block(target: Target, item: Any) -> ReplyBlock | None:
    match item.type:
        case "reasoning":
            summary = [
                {"type": "summary_text", "text": s.text} for s in item.summary or []
            ]
            text = "\n\n".join(s["text"] for s in summary) or "".join(
                c.text for c in item.content or []
            )
            data = {
                "id": item.id,
                "summary": summary,
                "encrypted_content": item.encrypted_content,
            }
            return ThinkingBlock(text=text, native=target.native(data))
        case "message":
            text = "".join(
                getattr(p, "text", None) or getattr(p, "refusal", None) or ""
                for p in item.content
            )
            data = {"id": item.id}
            if phase := getattr(item, "phase", None):
                data["phase"] = phase
            return TextBlock(text=text, native=target.native(data))
        case "function_call":
            args, invalid = arguments(item.arguments)
            data = {"arguments": item.arguments}
            if item.id:
                data["id"] = item.id
            return ToolCallBlock(
                call_id=item.call_id,
                name=item.name,
                args=args,
                invalid_args=invalid,
                native=target.native(data),
            )
    return None


def _usage(usage: Any) -> Usage:
    details = usage.input_tokens_details
    cached = getattr(details, "cached_tokens", None) or 0
    written = getattr(details, "cache_write_tokens", None) or 0
    return Usage(
        input=(usage.input_tokens or 0) - cached - written,
        cache_read=cached,
        cache_write=written,
        output=usage.output_tokens or 0,
        reasoning=getattr(usage.output_tokens_details, "reasoning_tokens", None) or 0,
    )


# ---- the request -----------------------------------------------------------------------------------------


def params(request: Request) -> dict[str, Any]:
    target = request.target
    system = (
        [{"role": "developer", "content": request.system}] if request.system else []
    )
    out: dict[str, Any] = {
        "model": target.model,
        "input": system + input_items(request.turns),
        "store": False,
        "prompt_cache_key": request.cache_key,
    }
    if request.tools:
        out["tools"] = [
            {
                "type": "function",
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema,
                "strict": False,  # the default would refuse most MCP schemas
            }
            for t in request.tools
        ]
    if target.reasons:
        reasoning = {}
        if target.effort and "effort" not in request.without:
            reasoning["effort"] = target.effort
        if "summary" not in request.without:
            reasoning["summary"] = "auto"
        if reasoning:
            out["reasoning"] = reasoning
            out["include"] = ["reasoning.encrypted_content"]
    return out


def input_items(turns: list[Turn]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for turn in turns:
        match turn:
            case UserTurn(content=content):
                out.append({"role": "user", "content": [_part(c) for c in content]})
            case Notice(text=text):
                out.append({"role": "developer", "content": text})
            case ModelTurn(blocks=blocks):
                out += [item for b in blocks if (item := _item(b))]
            case ToolTurn(call_id=call_id, content=content):
                text = [c for c in content if isinstance(c, str)]
                output: Any = "\n".join(text)
                if len(text) < len(content):
                    output = [_part(c) for c in content]
                out.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": output,
                    }
                )
    return out


def _part(item: str | Media) -> dict[str, Any]:
    if isinstance(item, str):
        return {"type": "input_text", "text": item}
    url = f"data:{item.mime_type};base64,{base64.b64encode(item.data).decode()}"
    if item.mime_type == PDF:
        return {"type": "input_file", "filename": "document.pdf", "file_data": url}
    return {"type": "input_image", "image_url": url, "detail": "auto"}


def _item(block: ReplyBlock) -> dict[str, Any] | None:
    data = block.native.data if block.native else {}
    match block:
        case ThinkingBlock():
            if not data.get(
                "encrypted_content"
            ):  # useless when nothing is stored at OpenAI
                return None
            return {
                "type": "reasoning",
                "id": data["id"],
                "summary": data.get("summary", []),
                "encrypted_content": data["encrypted_content"],
            }
        case TextBlock(text=text):
            if "id" not in data:
                return {"role": "assistant", "content": text}
            item = {
                "type": "message",
                "role": "assistant",
                "id": data["id"],
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
            if data.get("phase"):
                item["phase"] = data["phase"]
            return item
        case ToolCallBlock():
            item = {
                "type": "function_call",
                "call_id": block.call_id,
                "name": block.name,
                # as the model wrote them, so the provider's cache still matches
                "arguments": data.get("arguments")
                or json.dumps(block.args, ensure_ascii=False),
            }
            if "id" in data:
                item["id"] = data["id"]
            return item
