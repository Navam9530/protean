"""The providers' SDK clients, all on one HTTP client of Protean's own.

Where a key goes is decided here and nowhere else: every client gets its address and its key spelled
out, no redirect is followed, and what an SDK would otherwise take from the environment (another
base URL, an organization, extra headers, another backend) is turned off. The SDKs do not retry:
generate.py does, and records every try. They are imported when first used, as loading them takes
longer than loading the rest of Protean.
"""

import os
from typing import TYPE_CHECKING, Any

import httpx2

from protean import config

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from google import genai
    from openai import AsyncOpenAI

ANTHROPIC_URL = "https://api.anthropic.com"
OPENAI_URL = "https://api.openai.com/v1"
GOOGLE_URL = "https://generativelanguage.googleapis.com/"

_http: httpx2.AsyncClient | None = None


def http() -> httpx2.AsyncClient:
    global _http
    if _http is None:
        _http = httpx2.AsyncClient(
            timeout=_timeout(config.MODEL_READ_TIMEOUT), follow_redirects=False
        )
    return _http


async def close() -> None:
    global _http
    client, _http = _http, None
    if client:
        await client.aclose()


def _timeout(seconds: float) -> httpx2.Timeout:
    return httpx2.Timeout(seconds, connect=config.MODEL_CONNECT_TIMEOUT)


def _removed(variable: str, omit: Any, *names: str) -> dict[str, Any]:
    """Header settings that keep out `names` and whatever `variable` (name: value lines) adds."""
    lines = (os.environ.get(variable) or "").split("\n")
    added = [line.split(":", 1)[0].strip() for line in lines if ":" in line]
    return {name: omit for name in (*names, *added)}


def anthropic(
    key: str, *, timeout: float = config.MODEL_READ_TIMEOUT
) -> AsyncAnthropic:
    from anthropic import AsyncAnthropic, omit

    return AsyncAnthropic(
        api_key=key,
        base_url=ANTHROPIC_URL,
        max_retries=0,
        timeout=_timeout(timeout),
        http_client=http(),
        default_headers=_removed("ANTHROPIC_CUSTOM_HEADERS", omit),
    )


def openai(
    key: str, base_url: str | None = None, *, timeout: float = config.MODEL_READ_TIMEOUT
) -> AsyncOpenAI:
    """`key` is an API key or a ChatGPT sign-in's access token; `base_url` a compatible service's."""
    from openai import AsyncOpenAI, omit

    return AsyncOpenAI(
        api_key=key,
        base_url=base_url or OPENAI_URL,
        max_retries=0,
        timeout=_timeout(timeout),
        http_client=http(),
        default_headers=_removed(
            "OPENAI_CUSTOM_HEADERS", omit, "OpenAI-Organization", "OpenAI-Project"
        ),
    )


def google(key: str) -> genai.Client:
    """Close it after use (`await client.aio.aclose()`, `client.close()`)."""
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=key,
        vertexai=False,
        http_options=types.HttpOptions(
            base_url=GOOGLE_URL,
            api_version="v1beta",
            httpx_async_client=http(),
            timeout=config.MODEL_READ_TIMEOUT * 1000,  # milliseconds
        ),
    )
