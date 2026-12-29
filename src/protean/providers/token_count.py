"""How many tokens a list of tool definitions takes for a model.

The providers count it themselves (Anthropic `messages/count_tokens`, OpenAI
`responses/input_tokens`, Google `countTokens`), which is exact but needs the network and a key
that works. Where that cannot be asked (a ChatGPT sign-in, an OpenAI-compatible service) or does
not answer, the number is estimated from the length of the definitions, and said to be.
"""

import json
import logging
from typing import Any

import httpx2

from protean.providers import clients
from protean.providers.schemas import NAMES, ApiKey, Connection

log = logging.getLogger(__name__)

CHARS_PER_TOKEN = 3.5  # for the estimate: on the high side, as a limit should be
TIMEOUT = 20


class _Refused(Exception):
    """An SDK's call failed, with the provider's status if it answered."""

    def __init__(self, exc: Exception) -> None:
        super().__init__(type(exc).__name__)
        self.status: int | None = getattr(exc, "status_code", None)


def estimate(tools: list[dict]) -> int:
    return round(len(json.dumps(tools, separators=(",", ":"))) / CHARS_PER_TOKEN)


async def _anthropic(key: str, model: str, tools: list[dict]) -> int:
    from anthropic import AnthropicError

    client = clients.anthropic(key, timeout=TIMEOUT)
    messages: Any = [{"role": "user", "content": "x"}]
    declared: Any = tools
    try:
        without = await client.messages.count_tokens(model=model, messages=messages)
        with_tools = await client.messages.count_tokens(
            model=model, messages=messages, tools=declared
        )
    except AnthropicError as exc:
        raise _Refused(exc) from None
    return with_tools.input_tokens - without.input_tokens


async def _openai(key: str, model: str, tools: list[dict]) -> int:
    from openai import OpenAIError

    client = clients.openai(key, timeout=TIMEOUT)
    functions: Any = [
        {
            "type": "function",
            "name": t["name"],
            "description": t["description"],
            "parameters": t["input_schema"],
            "strict": False,
        }
        for t in tools
    ]
    try:
        without = await client.responses.input_tokens.count(model=model, input="x")
        with_tools = await client.responses.input_tokens.count(
            model=model, input="x", tools=functions
        )
    except OpenAIError as exc:
        raise _Refused(exc) from None
    return with_tools.input_tokens - without.input_tokens


async def _ask(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict:
    response = await clients.http().post(
        url, headers=headers, json=body, timeout=TIMEOUT
    )
    response.raise_for_status()
    return response.json()


async def _google(key: str, model: str, tools: list[dict]) -> int:
    # asked without the SDK, which cannot count tool definitions outside Google Cloud
    url = f"{clients.GOOGLE_URL}v1beta/models/{model}:countTokens"
    headers = {"x-goog-api-key": key}
    request = {
        "model": f"models/{model}",
        "contents": [{"role": "user", "parts": [{"text": "x"}]}],
    }
    declarations = [
        {
            "name": t["name"],
            "description": t["description"],
            "parametersJsonSchema": t["input_schema"],
        }
        for t in tools
    ]
    without = await _ask(url, headers, {"generateContentRequest": request})
    with_tools = await _ask(
        url,
        headers,
        {
            "generateContentRequest": {
                **request,
                "tools": [{"functionDeclarations": declarations}],
            }
        },
    )
    return int(with_tools["totalTokens"]) - int(without["totalTokens"])


_COUNT = {"anthropic": _anthropic, "openai": _openai, "google": _google}


async def count_tools(
    connection: Connection, model: str, tools: list[dict]
) -> tuple[int, str | None]:
    """The tokens `tools` take, and None; or an estimate, and why it is one."""
    name = NAMES[connection.provider]
    credential = connection.credential
    if not isinstance(credential, ApiKey):
        return estimate(tools), "a ChatGPT sign-in cannot count them"
    if credential.base_url:
        return estimate(tools), "an OpenAI-compatible service cannot count them"
    try:
        return await _COUNT[connection.provider](credential.key, model, tools), None
    except _Refused as exc:  # the status only: a body can say anything
        why = (
            f"{name} answered {exc.status}"
            if exc.status
            else f"{name} could not be reached"
        )
    except httpx2.HTTPStatusError as exc:
        why = f"{name} answered {exc.response.status_code}"
    except httpx2.HTTPError:
        why = f"{name} could not be reached"
    except KeyError, TypeError, ValueError:
        why = f"{name}'s answer was not understood"
    log.warning("Estimating the size of tool definitions: %s", why)
    return estimate(tools), why
