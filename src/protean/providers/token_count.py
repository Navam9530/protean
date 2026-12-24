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

from protean.providers.schemas import NAMES, ApiKey, Connection

log = logging.getLogger(__name__)

CHARS_PER_TOKEN = 3.5  # for the estimate: on the high side, as a limit should be


def estimate(tools: list[dict]) -> int:
    return round(len(json.dumps(tools, separators=(",", ":"))) / CHARS_PER_TOKEN)


async def _ask(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict:
    # its own client, which follows no redirect: the key goes to this address and no other
    async with httpx2.AsyncClient(timeout=20) as client:
        response = await client.post(url, headers=headers, json=body)
        response.raise_for_status()
        return response.json()


async def _anthropic(key: str, model: str, tools: list[dict]) -> int:
    url = "https://api.anthropic.com/v1/messages/count_tokens"
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    body = {"model": model, "messages": [{"role": "user", "content": "x"}]}
    without = await _ask(url, headers, body)
    with_tools = await _ask(url, headers, {**body, "tools": tools})
    return int(with_tools["input_tokens"]) - int(without["input_tokens"])


async def _openai(key: str, model: str, tools: list[dict]) -> int:
    url = "https://api.openai.com/v1/responses/input_tokens"
    headers = {"Authorization": f"Bearer {key}"}
    body = {"model": model, "input": "x"}
    functions = [
        {
            "type": "function",
            "name": t["name"],
            "description": t["description"],
            "parameters": t["input_schema"],
            "strict": False,
        }
        for t in tools
    ]
    without = await _ask(url, headers, body)
    with_tools = await _ask(url, headers, {**body, "tools": functions})
    return int(with_tools["input_tokens"]) - int(without["input_tokens"])


async def _google(key: str, model: str, tools: list[dict]) -> int:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:countTokens"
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
    except httpx2.HTTPStatusError as exc:  # the status only: a body can say anything
        why = f"{name} answered {exc.response.status_code}"
    except httpx2.HTTPError:
        why = f"{name} could not be reached"
    except KeyError, TypeError, ValueError:
        why = f"{name}'s answer was not understood"
    log.warning("Estimating the size of tool definitions: %s", why)
    return estimate(tools), why
