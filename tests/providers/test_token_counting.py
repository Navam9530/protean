"""How large the tool definitions are, as the provider counts them or as an estimate."""

import asyncio

import httpx2
import httpx2_respx
import pytest

from protean.providers import connections as store
from protean.providers import token_count
from protean.providers.schemas import ApiKey, Connection

TOOLS = [{"name": "bash", "description": "Run it.", "input_schema": {"type": "object"}}]


@pytest.fixture(autouse=True)
def no_token_counting() -> None:
    """These tests answer for the providers themselves."""


def key_of(provider, **more) -> Connection:
    return Connection(
        id=store.new_id(),
        provider=provider,
        label="Work",
        credential=ApiKey(type="apiKey", key="sk-SECRET", **more),
    )


@pytest.mark.parametrize(
    ("provider", "url", "field"),
    [
        (
            "anthropic",
            "https://api.anthropic.com/v1/messages/count_tokens",
            "input_tokens",
        ),
        (
            "openai",
            "https://api.openai.com/v1/responses/input_tokens",
            "input_tokens",
        ),
        (
            "google",
            "https://generativelanguage.googleapis.com/v1beta/models/m:countTokens",
            "totalTokens",
        ),
    ],
)
def test_the_provider_counts_what_the_tools_add(provider, url, field) -> None:
    with httpx2_respx.mock as m:
        m.post(url).mock(
            side_effect=[
                httpx2.Response(200, json={field: 8}),
                httpx2.Response(200, json={field: 508}),
            ]
        )
        got = asyncio.run(token_count.count_tools(key_of(provider), "m", TOOLS))
    assert got == (500, None)


def test_a_provider_that_refuses_gives_an_estimate_without_the_key() -> None:
    with httpx2_respx.mock as m:
        m.post(url__startswith="https://api.anthropic.com/").respond(401)
        used, why = asyncio.run(
            token_count.count_tools(key_of("anthropic"), "m", TOOLS)
        )
    assert used == token_count.estimate(TOOLS) and why == "Anthropic answered 401"


def test_a_compatible_service_is_not_asked() -> None:
    connection = key_of("openai", base_url="http://localhost:11434/v1")
    used, why = asyncio.run(token_count.count_tools(connection, "m", TOOLS))
    assert used == token_count.estimate(TOOLS) and why and "compatible" in why
