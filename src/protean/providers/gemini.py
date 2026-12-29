"""Gemini, through google-genai. A thought signature goes back on the part it came on; a call made
by another model gets the placeholder Google gives for that."""

import base64
import json
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import httpx2
from google.genai import errors, types

from protean.chat.schemas import (
    ReplyBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    Usage,
)
from protean.providers import clients
from protean.providers.adapter import (
    Adapter,
    Block,
    Event,
    Media,
    ModelTurn,
    Notice,
    ProviderError,
    Request,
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
    cut_off,
    failure,
    retry_after,
    tagged,
    unreachable,
)

TITLE = "Google"
PLACEHOLDER = b"skip_thought_signature_validator"
REFUSALS = {
    "SAFETY",
    "RECITATION",
    "LANGUAGE",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "IMAGE_SAFETY",
    "IMAGE_PROHIBITED_CONTENT",
    "IMAGE_RECITATION",
    "MODEL_ARMOR",
}
LEVELS = {
    "low": "LOW",
    "medium": "MEDIUM",
    "high": "HIGH",
    "xhigh": "XHIGH",
    "max": "XHIGH",
}
BUDGETS = {"low": 2048, "medium": 8192, "high": 16384, "xhigh": 24576, "max": 24576}
_VERSION = re.compile(r"gemini-(\d+)(?:\.(\d+))?")


def version(model: str) -> tuple[int, int]:
    """(major, minor) of a Gemini model; a name that says none counts as new."""
    found = _VERSION.match(model)
    return (int(found[1]), int(found[2] or 0)) if found else (99, 0)


def wire_name(name: str) -> str:
    """A tool name Gemini accepts: it must start with a letter or `_`."""
    return name if re.match(r"[A-Za-z_]", name) else f"_{name}"


class Gemini(Adapter):
    async def stream(self, request: Request) -> AsyncIterator[Event]:
        target = request.target
        client = clients.google(api_key(target.connection))
        reading = _Reading(target, {wire_name(t.name): t.name for t in request.tools})
        try:
            stream = await client.aio.models.generate_content_stream(
                model=target.model,
                contents=contents(request),
                config=config_of(request),
            )
            async for chunk in stream:
                for event in reading.chunk(chunk):
                    yield event
        except errors.APIError as exc:
            headers = getattr(exc.response, "headers", None)
            raise failure(
                TITLE,
                status=exc.code,
                code=exc.status,
                message=exc.message,
                body=exc.details,
                wait=retry_after(headers) or _retry_delay(exc.details),
            ) from exc
        except httpx2.HTTPError:
            raise unreachable(TITLE) from None
        finally:
            await client.aio.aclose()
            client.close()
        for event in reading.finish():
            yield event


def _retry_delay(details: Any) -> float | None:
    """The wait Google writes in the error itself (`retryDelay: "17s"`)."""
    error = details.get("error", details) if isinstance(details, dict) else {}
    for item in error.get("details") or []:
        delay = item.get("retryDelay", "") if isinstance(item, dict) else ""
        if delay.endswith("s"):
            try:
                return float(delay[:-1])
            except ValueError:
                return None
    return None


@dataclass
class _Open:
    kind: str  # "text" or "thinking"
    index: int
    text: str = ""
    signature: bytes | None = None


@dataclass
class _Reading:
    """The reply as it streams. Text that comes in pieces is one block, ended by a signature."""

    target: Target
    names: dict[str, str]  # a tool's wire name to its own
    count: int = 0
    open: _Open | None = None
    finish_reason: str | None = None
    blocked: bool = False
    request_id: str | None = None

    def chunk(self, chunk: Any) -> Iterator[Event]:
        self.request_id = chunk.response_id or self.request_id
        if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
            self.blocked = True
        if chunk.usage_metadata:
            yield UsageSeen(_usage(chunk.usage_metadata))
        candidate = chunk.candidates[0] if chunk.candidates else None
        if not candidate:
            return
        for part in (candidate.content.parts if candidate.content else None) or []:
            if part.function_call:
                yield from self.close()
                yield from self._call(part)
            elif part.text or part.thought_signature:
                yield from self._text(part)
        if candidate.finish_reason:
            self.finish_reason = candidate.finish_reason.value

    def _text(self, part: Any) -> Iterator[Event]:
        kind = "thinking" if part.thought else "text"
        if (
            part.thought_signature and not part.text
        ):  # its own part: never joined to another
            yield from self.close()
            self.open = _Open(kind, self._next(), signature=part.thought_signature)
            yield from self.close()
            return
        if self.open and self.open.kind != kind:
            yield from self.close()
        if self.open is None:
            self.open = _Open(kind, self._next())
        self.open.text += part.text
        delta = ThinkingDelta if kind == "thinking" else TextDelta
        yield delta(self.open.index, part.text)
        if part.thought_signature:
            self.open.signature = part.thought_signature
            yield from self.close()

    def _call(self, part: Any) -> Iterator[Event]:
        made = part.function_call
        call_id = made.id or f"call_{uuid.uuid4().hex}"
        name = self.names.get(made.name or "", made.name or "")
        args = made.args or {}
        index = self._next()
        yield ToolStart(index, call_id, name)
        yield ToolDelta(index, json.dumps(args, ensure_ascii=False))
        data = _signed(part.thought_signature)
        block = ToolCallBlock(
            call_id=call_id, name=name, args=args, native=self.target.native(data)
        )
        yield Block(index, block)

    def _next(self) -> int:
        self.count += 1
        return self.count - 1

    def close(self) -> Iterator[Event]:
        if self.open is None:
            return
        part, self.open = self.open, None
        data = _signed(part.signature)
        if part.kind == "thinking":
            yield Block(
                part.index,
                ThinkingBlock(text=part.text, native=self.target.native(data)),
            )
        else:
            native = self.target.native(data) if data else None
            yield Block(part.index, TextBlock(text=part.text, native=native))

    def finish(self) -> Iterator[Event]:
        yield from self.close()
        reason = self.finish_reason
        if self.blocked or reason in REFUSALS:
            yield Stopped("refusal", self.request_id)
        elif reason == "STOP":
            yield Stopped("end_turn", self.request_id)
        elif reason == "MAX_TOKENS":
            yield Stopped("max_tokens", self.request_id)
        elif reason is None:
            raise cut_off(TITLE)
        else:
            code = (
                "rejected_thinking"
                if reason == "MISSING_THOUGHT_SIGNATURE"
                else "bad_response"
            )
            raise ProviderError(
                code, f"Google stopped the reply: {reason}.", retryable=True
            )


def _signed(signature: bytes | None) -> dict[str, str]:
    return (
        {"thoughtSignature": base64.b64encode(signature).decode()} if signature else {}
    )


def _usage(usage: Any) -> Usage:
    prompt = usage.prompt_token_count or 0
    cached = usage.cached_content_token_count or 0
    thoughts = usage.thoughts_token_count or 0
    return Usage(
        input=prompt - cached,
        cache_read=cached,
        output=(usage.candidates_token_count or 0) + thoughts,
        reasoning=thoughts,
    )


# ---- the request -----------------------------------------------------------------------------------------


def config_of(request: Request) -> types.GenerateContentConfig:
    target = request.target
    thinking = None
    if target.reasons and "effort" not in request.without:
        thinking = types.ThinkingConfig(include_thoughts=True)
        if target.effort and target.model.startswith("gemini"):
            if version(target.model) < (3, 0):
                thinking.thinking_budget = BUDGETS[target.effort]
            else:
                thinking.thinking_level = types.ThinkingLevel(LEVELS[target.effort])
    declarations = [
        types.FunctionDeclaration(
            name=wire_name(t.name),
            description=t.description,
            parameters_json_schema=t.input_schema,
        )
        for t in request.tools
    ]
    return types.GenerateContentConfig(
        system_instruction=request.system or None,
        tools=[types.Tool(function_declarations=declarations)]
        if declarations
        else None,
        thinking_config=thinking,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )


def contents(request: Request) -> list[types.Content]:
    model = request.target.model
    in_results = model.startswith("gemini") and version(model) >= (3, 0)
    out: list[
        tuple[str, list[types.Part]]
    ] = []  # neighbours of one role are one content
    later: list[
        types.Part
    ] = []  # images of results, for a model that takes none inside one

    def add(role: str, parts: list[types.Part]) -> None:
        if out and out[-1][0] == role:
            out[-1][1].extend(parts)
        else:
            out.append((role, list(parts)))

    def flush() -> None:
        if later:
            add("user", later)
            later.clear()

    for turn in request.turns:
        if not isinstance(turn, ToolTurn):
            flush()
        match turn:
            case UserTurn(content=content):
                add("user", [_part(c) for c in content])
            case Notice():
                add("user", [types.Part(text=tagged(turn))])
            case ModelTurn(blocks=blocks):
                add("model", _reply(blocks))
            case ToolTurn():
                text = "\n".join(c for c in turn.content if isinstance(c, str))
                media = [c for c in turn.content if isinstance(c, Media)]
                response = types.FunctionResponse(
                    id=turn.call_id,
                    name=wire_name(turn.name),
                    response={"error" if turn.error else "output": text},
                )
                if media and in_results:
                    response.parts = [
                        types.FunctionResponsePart(
                            inline_data=types.FunctionResponseBlob(
                                mime_type=m.mime_type, data=m.data
                            )
                        )
                        for m in media
                    ]
                else:
                    later.extend(_part(m) for m in media)
                add("user", [types.Part(function_response=response)])
    flush()
    return [types.Content(role=role, parts=parts) for role, parts in out]


def _part(item: str | Media) -> types.Part:
    if isinstance(item, str):
        return types.Part(text=item)
    return types.Part(inline_data=types.Blob(mime_type=item.mime_type, data=item.data))


def _signature(block: ReplyBlock) -> bytes | None:
    value = block.native.data.get("thoughtSignature") if block.native else None
    return base64.b64decode(value) if value else None


def _reply(blocks: list[ReplyBlock]) -> list[types.Part]:
    signed = any(isinstance(b, ToolCallBlock) and _signature(b) for b in blocks)
    out: list[types.Part] = []
    for block in blocks:
        signature = _signature(block)
        match block:
            case ToolCallBlock():
                if not signed:  # another model's calls
                    signature, signed = PLACEHOLDER, True
                call = types.FunctionCall(
                    id=block.call_id, name=wire_name(block.name), args=block.args
                )
                out.append(types.Part(function_call=call, thought_signature=signature))
            case ThinkingBlock(text=text) if text or signature:
                out.append(
                    types.Part(text=text, thought=True, thought_signature=signature)
                )
            case TextBlock(text=text):
                out.append(types.Part(text=text, thought_signature=signature))
    return out
