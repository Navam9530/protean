"""Each adapter against its provider's stream, through the real SDK: what is asked, and what is
recorded of the answer."""

import httpx2
import httpx2_respx
import pytest
from provider_fake import body, collect, run, sse, target

from protean.chat.schemas import (
    AssistantData,
    ReplyBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolDef,
)
from protean.providers.adapter import (
    Media,
    ModelTurn,
    Notice,
    Request,
    Target,
    TextDelta,
    ThinkingDelta,
    ToolDelta,
    ToolStart,
    ToolTurn,
    UserTurn,
    adapter_for,
)
from protean.providers.generate import generate

TOOLS = [
    ToolDef(
        name="bash",
        description="Run it.",
        input_schema={"type": "object", "properties": {"command": {"type": "string"}}},
    )
]
ANTHROPIC = "https://api.anthropic.com/v1/messages"
OPENAI = "https://api.openai.com/v1/responses"
LOCAL = "http://localhost:11434/v1"
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3-pro:streamGenerateContent"


@pytest.fixture(autouse=True)
def no_provider_calls() -> None:
    """These tests answer for the providers themselves."""


def request(to: Target, *turns, tools=TOOLS, without=frozenset()) -> Request:
    return Request(
        to,
        "be brief",
        tools,
        list(turns) or [UserTurn(["list the files"])],
        "key",
        without,
    )


def answered(to: Target, made: Request) -> tuple[list, AssistantData]:
    """The events of one reply, and its entry (the last try's)."""
    items = run(collect(generate(adapter_for(to), lambda _: made)))
    events = [i for i in items if not isinstance(i, AssistantData)]
    return events, items[-1]


def of_type(events: list, kind: type) -> list:
    return [e for e in events if isinstance(e, kind)]


def made_call(entry: AssistantData) -> ToolCallBlock:
    return next(b for b in entry.content if isinstance(b, ToolCallBlock))


# ---- Claude ----------------------------------------------------------------------------------------------


def claude_stream(stop: str = "tool_use") -> httpx2.Response:
    usage = {
        "input_tokens": 12,
        "output_tokens": 1,
        "cache_creation_input_tokens": 100,
        "cache_read_input_tokens": 7,
    }
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "content": [],
        "model": "claude-fable-5-2",
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }

    def block(index: int, start: dict, *deltas: dict) -> list[dict]:
        return [
            {"type": "content_block_start", "index": index, "content_block": start},
            *(
                {"type": "content_block_delta", "index": index, "delta": d}
                for d in deltas
            ),
            {"type": "content_block_stop", "index": index},
        ]

    return sse(
        [
            {"type": "message_start", "message": message},
            *block(
                0,
                {"type": "thinking", "thinking": "", "signature": ""},
                {"type": "thinking_delta", "thinking": "Let me look."},
                {"type": "signature_delta", "signature": "SIG"},
            ),
            *block(
                1,
                {"type": "text", "text": ""},
                {"type": "text_delta", "text": "Looking."},
            ),
            *block(
                2,
                {"type": "tool_use", "id": "toolu_1", "name": "bash", "input": {}},
                {"type": "input_json_delta", "partial_json": '{"command": '},
                {"type": "input_json_delta", "partial_json": '"ls"}'},
            ),
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {
                    "output_tokens": 42,
                    "output_tokens_details": {"thinking_tokens": 10},
                },
            },
            {"type": "message_stop"},
        ],
        named=True,
    )


def test_claude_streams_a_tool_call_and_records_it() -> None:
    to = target("anthropic", "claude-fable-5-2")
    with httpx2_respx.mock as m:
        route = m.post(ANTHROPIC).mock(return_value=claude_stream())
        events, entry = answered(to, request(to))

    assert [e.text for e in of_type(events, ThinkingDelta)] == ["Let me look."]
    assert [e.text for e in of_type(events, TextDelta)] == ["Looking."]
    assert [(e.call_id, e.name) for e in of_type(events, ToolStart)] == [
        ("toolu_1", "bash")
    ]
    assert "".join(e.text for e in of_type(events, ToolDelta)) == '{"command": "ls"}'
    thinking, text, call = entry.content
    assert isinstance(thinking, ThinkingBlock) and isinstance(text, TextBlock)
    assert isinstance(call, ToolCallBlock)
    assert thinking.text == "Let me look." and thinking.native.data == {
        "signature": "SIG"
    }
    assert text.text == "Looking." and call.args == {"command": "ls"}
    assert (
        entry.stop == "tool_use" and entry.request_id == "req_1" and entry.attempt == 1
    )
    used = entry.usage
    assert (
        used.input,
        used.cache_read,
        used.cache_write,
        used.output,
        used.reasoning,
    ) == (
        12,
        7,
        100,
        42,
        10,
    )
    assert entry.cost and entry.cost.billing == "metered"
    assert entry.timing.ttft_ms is not None

    sent = body(route)
    assert sent["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert sent["output_config"] == {"effort": "medium"}
    cache = {"type": "ephemeral"}
    assert sent["system"] == [
        {"type": "text", "text": "be brief", "cache_control": cache}
    ]
    assert sent["tools"][-1]["cache_control"] == cache
    assert sent["tools"][-1]["eager_input_streaming"] is True
    assert sent["messages"][-1]["content"][-1]["cache_control"] == cache
    assert route.calls[0].request.headers["authorization"] == "Bearer sk-SECRET"


def test_claude_gets_its_history_back_in_its_own_shape() -> None:
    to = target("anthropic", "claude-fable-5-2")
    with httpx2_respx.mock as m:
        route = m.post(ANTHROPIC).mock(
            side_effect=[claude_stream(), claude_stream("end_turn")]
        )
        _, first = answered(to, request(to))
        turns = [
            UserTurn(["list the files"]),
            ModelTurn(first.content),
            ToolTurn("toolu_1", "bash", ["a.txt", Media("image/png", b"PNG")]),
            Notice("You were stopped.", "interrupted"),
        ]
        answered(to, request(to, *turns))

    messages = body(route)["messages"]
    assert [b["type"] for b in messages[1]["content"]] == [
        "thinking",
        "text",
        "tool_use",
    ]
    assert messages[1]["content"][0]["signature"] == "SIG"
    result = messages[2]["content"][0]
    assert result["tool_use_id"] == "toolu_1"
    assert [b["type"] for b in result["content"]] == ["text", "image"]
    # a system message where the model takes one, after the user's and last
    assert messages[3] == {"role": "system", "content": "You were stopped."}


def test_an_older_claude_gets_a_thinking_budget_and_tagged_notices() -> None:
    to = target("anthropic", "claude-haiku-4-5", effort="high")
    with httpx2_respx.mock as m:
        route = m.post(ANTHROPIC).mock(return_value=claude_stream())
        answered(to, request(to, UserTurn(["hi"]), Notice("Stopped.", "interrupted")))
    sent = body(route)
    assert sent["thinking"] == {"type": "enabled", "budget_tokens": 16384}
    assert "output_config" not in sent
    assert (
        sent["messages"][-1]["content"][-1]["text"]
        == "<interrupted>\nStopped.\n</interrupted>"
    )


@pytest.mark.parametrize(
    ("status", "error", "message", "code", "retried"),
    [
        (429, "rate_limit_error", "slow down", "rate_limit", True),
        (529, "overloaded_error", "busy", "overloaded", True),
        (401, "authentication_error", "invalid x-api-key", "auth", False),
        (
            400,
            "invalid_request_error",
            "prompt is too long: 9 > 8",
            "context_overflow",
            False,
        ),
        (
            400,
            "invalid_request_error",
            "Invalid `signature` in `thinking` block",
            "rejected_thinking",
            True,
        ),
        (
            400,
            "invalid_request_error",
            "messages.0.content.0.image: too large",
            "rejected_images",
            True,
        ),
        (
            400,
            "invalid_request_error",
            "This model does not support effort.",
            "rejected_effort",
            True,
        ),
        (400, "invalid_request_error", "bad request", "invalid_request", False),
    ],
)
def test_claude_errors_are_told_apart(
    status, error, message, code, retried, monkeypatch
) -> None:
    monkeypatch.setattr("protean.config.MODEL_TRIES", 1)
    to = target("anthropic", "claude-fable-5-2")
    answer = httpx2.Response(
        status,
        json={"type": "error", "error": {"type": error, "message": message}},
        headers={"request-id": "req_9", "retry-after": "3"},
    )
    with httpx2_respx.mock as m:
        m.post(ANTHROPIC).mock(return_value=answer)
        _, entry = answered(to, request(to))
    assert entry.stop == "error" and entry.request_id == "req_9" and entry.error
    assert (entry.error.code, entry.error.message) == (code, f"Anthropic: {message}")
    assert "sk-SECRET" not in entry.model_dump_json()


def test_claude_overloaded_mid_stream_is_tried_again_with_what_it_said(
    monkeypatch,
) -> None:
    monkeypatch.setattr("protean.config.RETRY_DELAY", 0)
    to = target("anthropic", "claude-fable-5-2")
    broken = sse(
        [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_0",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": "claude-fable-5-2",
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 3, "output_tokens": 1},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Hal"},
            },
            {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}},
        ],
        named=True,
    )
    with httpx2_respx.mock as m:
        m.post(ANTHROPIC).mock(side_effect=[broken, claude_stream("end_turn")])
        items = run(collect(generate(adapter_for(to), lambda _: request(to))))
    first, second = (i for i in items if isinstance(i, AssistantData))
    assert (first.attempt, first.stop, first.error.code) == (1, "error", "overloaded")
    assert first.content[0].text == "Hal"
    assert (second.attempt, second.stop) == (2, "tool_use")  # it ends with a call


# ---- OpenAI ----------------------------------------------------------------------------------------------


def openai_stream(*, failed: dict | None = None) -> httpx2.Response:
    reasoning = {"type": "reasoning", "id": "rs_1", "summary": []}
    done_reasoning = {
        **reasoning,
        "summary": [{"type": "summary_text", "text": "Thinking"}],
        "encrypted_content": "ENC",
    }
    call = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "bash",
        "arguments": "",
    }
    response = {
        "id": "resp_1",
        "object": "response",
        "status": "completed",
        "output": [],
    }
    usage = {
        "input_tokens": 100,
        "input_tokens_details": {"cached_tokens": 40, "cache_write_tokens": 0},
        "output_tokens": 20,
        "output_tokens_details": {"reasoning_tokens": 5},
        "total_tokens": 120,
    }
    last = (
        {
            "type": "response.failed",
            "response": {**response, "status": "failed", "error": failed},
        }
        if failed
        else {"type": "response.completed", "response": {**response, "usage": usage}}
    )
    events = [
        {"type": "response.created", "response": {**response, "status": "in_progress"}},
        {"type": "response.output_item.added", "output_index": 0, "item": reasoning},
        {
            "type": "response.reasoning_summary_text.delta",
            "output_index": 0,
            "summary_index": 0,
            "item_id": "rs_1",
            "delta": "Thinking",
        },
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": done_reasoning,
        },
        {"type": "response.output_item.added", "output_index": 1, "item": call},
        {
            "type": "response.function_call_arguments.delta",
            "output_index": 1,
            "item_id": "fc_1",
            "delta": '{"command":"ls"}',
        },
        {
            "type": "response.output_item.done",
            "output_index": 1,
            "item": {**call, "arguments": '{"command":"ls"}', "status": "completed"},
        },
        last,
    ]
    return sse([{**e, "sequence_number": n} for n, e in enumerate(events)], named=True)


def test_openai_streams_a_tool_call_and_gets_it_back_with_its_reasoning() -> None:
    to = target("openai", "gpt-6-sol")
    with httpx2_respx.mock as m:
        route = m.post(OPENAI).mock(return_value=openai_stream())
        events, entry = answered(to, request(to))
        turns = [
            UserTurn(["list the files"]),
            ModelTurn(entry.content),
            ToolTurn("call_1", "bash", ["a.txt"]),
            Notice("A server went down.", "mcp_down"),
        ]
        answered(to, request(to, *turns))

    assert [e.text for e in of_type(events, ThinkingDelta)] == ["Thinking"]
    thinking, call = entry.content
    assert isinstance(thinking, ThinkingBlock) and isinstance(call, ToolCallBlock)
    assert thinking.native.data["encrypted_content"] == "ENC"
    assert call.args == {"command": "ls"}
    assert entry.stop == "tool_use" and entry.request_id == "req_1"
    used = entry.usage
    assert (used.input, used.cache_read, used.output, used.reasoning) == (60, 40, 20, 5)

    first = body(route, 0)
    assert first["store"] is False and first["prompt_cache_key"] == "key"
    assert first["include"] == ["reasoning.encrypted_content"]
    assert first["reasoning"] == {"effort": "medium", "summary": "auto"}
    assert first["tools"][0]["strict"] is False
    assert first["input"][0] == {"role": "developer", "content": "be brief"}
    assert not {"max_output_tokens", "temperature", "previous_response_id"} & set(first)
    again = body(route)["input"]
    assert [i.get("type", i.get("role")) for i in again] == [
        "developer",
        "user",
        "reasoning",
        "function_call",
        "function_call_output",
        "developer",
    ]
    assert again[2]["id"] == "rs_1" and again[3]["id"] == "fc_1"
    assert again[3]["arguments"] == '{"command":"ls"}'


def test_openai_says_when_a_chatgpt_plan_is_used_up_and_is_not_asked_again() -> None:
    to = target("openai", "gpt-6-sol")
    error = {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}
    with httpx2_respx.mock as m:
        route = m.post(OPENAI).mock(return_value=openai_stream(failed=error))
        _, entry = answered(to, request(to))
    assert entry.error and entry.error.code == "usage_limit"
    assert "chatgpt.com/settings/usage" in entry.error.message
    assert len(route.calls) == 1


# ---- a compatible service --------------------------------------------------------------------------------


def chunks(
    *deltas: tuple[dict, str | None], usage: dict | None = None
) -> httpx2.Response:
    base = {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
    }
    events: list[dict] = [
        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        for delta, reason in deltas
    ]
    if usage:
        events.append({**base, "choices": [], "usage": usage})
    return sse(events, end="data: [DONE]\n\n")


def test_a_compatible_service_streams_reasoning_text_and_a_call() -> None:
    to = target("openai", "qwen3", base_url=LOCAL)
    call = {
        "index": 0,
        "id": "call_1",
        "type": "function",
        "function": {"name": "bash", "arguments": ""},
    }
    answer = chunks(
        ({"role": "assistant", "reasoning": "hm"}, None),
        ({"content": "Looking."}, None),
        ({"tool_calls": [call]}, None),
        (
            {
                "tool_calls": [
                    {"index": 0, "function": {"arguments": '{"command": "ls"}'}}
                ]
            },
            None,
        ),
        ({}, "tool_calls"),
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )
    with httpx2_respx.mock as m:
        route = m.post(f"{LOCAL}/chat/completions").mock(return_value=answer)
        _, entry = answered(to, request(to))

    thinking, text, made = entry.content
    assert isinstance(thinking, ThinkingBlock) and isinstance(text, TextBlock)
    assert isinstance(made, ToolCallBlock)
    assert (thinking.text, text.text, made.args) == (
        "hm",
        "Looking.",
        {"command": "ls"},
    )
    assert (
        entry.stop == "tool_use" and entry.usage.input == 10 and entry.usage.output == 5
    )
    assert entry.cost and entry.cost.usd is None
    assert entry.model.api == "chat-completions"
    sent = body(route)
    assert sent["reasoning_effort"] == "medium"  # Ollama, known by its port
    assert sent["stream_options"] == {"include_usage": True}
    assert sent["messages"][0] == {"role": "system", "content": "be brief"}


def test_a_service_it_does_not_know_is_sent_nothing_about_reasoning_and_images_after_results() -> (
    None
):
    to = target("openai", "m", base_url="http://localhost:8000/v1")
    turns = [
        UserTurn(["look"]),
        ModelTurn([]),
        ToolTurn("call_1", "bash", ["Image attached", Media("image/png", b"PNG")]),
    ]
    with httpx2_respx.mock as m:
        route = m.post("http://localhost:8000/v1/chat/completions").mock(
            return_value=chunks(({"content": "ok"}, "stop"))
        )
        _, entry = answered(to, request(to, *turns))
    sent = body(route)
    assert "reasoning_effort" not in sent and "extra_body" not in sent
    assert [m["role"] for m in sent["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
        "user",
    ]
    assert sent["messages"][-1]["content"][1]["type"] == "image_url"
    assert entry.stop == "end_turn"


def test_deepseek_gets_the_reasoning_of_every_reply_back_when_there_are_tools() -> None:
    to = target("openai", "deepseek-v4", base_url="https://api.deepseek.com")
    thought = {
        "type": "thinking",
        "text": "earlier",
        "native": to.native({}).model_dump(by_alias=True),
    }
    ours = AssistantData.model_validate(
        {
            "content": [thought, {"type": "text", "text": "a"}],
            "stop": "end_turn",
            "model": to.ref().model_dump(),
            "timing": {"started": 1},
        }
    )
    other: list[ReplyBlock] = [b for b in ours.content if b.type == "text"]
    turns = [
        UserTurn(["x"]),
        ModelTurn(ours.content),
        UserTurn(["y"]),
        ModelTurn(other),
        UserTurn(["z"]),
    ]
    with httpx2_respx.mock as m:
        route = m.post("https://api.deepseek.com/chat/completions").mock(
            side_effect=[chunks(({"content": "ok"}, "stop"))] * 2
        )
        answered(to, request(to, *turns))
        answered(to, request(to, *turns, without=frozenset({"thinking"})))
    replies = [m for m in body(route, 0)["messages"] if m["role"] == "assistant"]
    assert [r["reasoning_content"] for r in replies] == ["earlier", ""]
    off = body(route, 1)
    assert off["thinking"] == {"type": "disabled"}
    assert "reasoning_content" not in off["messages"][2]


# ---- Gemini ----------------------------------------------------------------------------------------------


def gemini_stream() -> httpx2.Response:
    def chunk(*parts: dict, **more) -> dict:
        candidate = {"content": {"role": "model", "parts": list(parts)}, "index": 0}
        candidate.update({k: more.pop(k) for k in ("finishReason",) if k in more})
        return {"candidates": [candidate], "responseId": "resp_g", **more}

    return sse(
        [
            chunk({"text": "Let me ", "thought": True}),
            chunk({"text": "look.", "thought": True}),
            chunk({"text": "Listing."}),
            chunk(
                {
                    "functionCall": {"name": "bash", "args": {"command": "ls"}},
                    "thoughtSignature": "c2ln",
                }
            ),
            chunk(
                {"text": "", "thoughtSignature": "ZW5k"},
                finishReason="STOP",
                usageMetadata={
                    "promptTokenCount": 50,
                    "cachedContentTokenCount": 20,
                    "candidatesTokenCount": 7,
                    "thoughtsTokenCount": 3,
                },
            ),
        ]
    )


def test_gemini_streams_a_call_and_keeps_signatures_where_they_came() -> None:
    to = target("google", "gemini-3-pro", effort="max")
    with httpx2_respx.mock as m:
        route = m.post(url__startswith=GOOGLE).mock(return_value=gemini_stream())
        events, entry = answered(to, request(to))
        turns = [
            UserTurn(["list the files"]),
            ModelTurn(entry.content),
            ToolTurn(
                made_call(entry).call_id, "bash", ["a.txt", Media("image/png", b"PNG")]
            ),
        ]
        answered(to, request(to, *turns))

    assert "".join(e.text for e in of_type(events, ThinkingDelta)) == "Let me look."
    thinking, text, call, last = entry.content
    assert isinstance(thinking, ThinkingBlock) and isinstance(text, TextBlock)
    assert isinstance(call, ToolCallBlock) and isinstance(last, TextBlock)
    assert (thinking.text, text.text, call.args) == (
        "Let me look.",
        "Listing.",
        {"command": "ls"},
    )
    assert call.native and call.native.data == {"thoughtSignature": "c2ln"}
    assert last.native and (last.text, last.native.data) == (
        "",
        {"thoughtSignature": "ZW5k"},
    )
    assert entry.stop == "tool_use" and entry.request_id == "resp_g"
    used = entry.usage
    assert (used.input, used.cache_read, used.output, used.reasoning) == (30, 20, 10, 3)

    first = body(route, 0)
    assert first["generationConfig"]["thinkingConfig"] == {  # either spelling is taken
        "include_thoughts": True,
        "thinking_level": "XHIGH",
    }
    assert first["systemInstruction"]["parts"] == [{"text": "be brief"}]
    declared = first["tools"][0]["functionDeclarations"][0]
    assert declared["parameters_json_schema"]["type"] == "object"
    contents = body(route)["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    signatures = [p.get("thoughtSignature") for p in contents[1]["parts"]]
    assert signatures == [None, None, "c2ln", "ZW5k"]
    response = contents[2]["parts"][0]["functionResponse"]
    assert response["response"] == {"output": "a.txt"}
    assert response["parts"] == [
        {"inline_data": {"mime_type": "image/png", "data": "UE5H"}}
    ]


def test_gemini_is_given_its_placeholder_for_another_models_calls() -> None:
    to = target("google", "gemini-3-pro")
    other = AssistantData.model_validate(
        {
            "content": [
                {"type": "tool_call", "callId": "a", "name": "bash", "args": {}},
                {"type": "tool_call", "callId": "b", "name": "bash", "args": {}},
            ],
            "stop": "tool_use",
            "model": to.ref().model_dump(),
            "timing": {"started": 1},
        }
    )
    turns = [
        UserTurn(["x"]),
        ModelTurn(other.content),
        ToolTurn("a", "bash", ["1"]),
        ToolTurn("b", "bash", ["2"]),
    ]
    with httpx2_respx.mock as m:
        route = m.post(url__startswith=GOOGLE).mock(return_value=gemini_stream())
        answered(to, request(to, *turns))
    contents = body(route)["contents"]
    first, second = contents[1]["parts"]
    assert first["thoughtSignature"] == "c2tpcF90aG91Z2h0X3NpZ25hdHVyZV92YWxpZGF0b3I="
    assert "thoughtSignature" not in second
    assert len(contents[2]["parts"]) == 2  # both results in one content


def test_gemini_errors_carry_the_wait_google_asks_for(monkeypatch) -> None:
    monkeypatch.setattr("protean.config.MODEL_TRIES", 1)
    to = target("google", "gemini-3-pro")
    error = {
        "error": {
            "code": 429,
            "message": "Resource has been exhausted",
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": "17s",
                }
            ],
        }
    }
    with httpx2_respx.mock as m:
        m.post(url__startswith=GOOGLE).mock(
            return_value=httpx2.Response(429, json=error)
        )
        _, entry = answered(to, request(to))
    assert entry.error and entry.error.code == "rate_limit"
    assert entry.error.message.startswith("Google: ")
