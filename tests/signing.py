"""Helpers for the tests of signing in: an entry for the fake server, a person who signs in at the
address they are given, and the events of a sign-in."""

import asyncio
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from oauth_fake import Fake

from protean.core.errors import AppError
from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime.mcp import oauth, signin

NAME = "me_crew"


def entry(fake: Fake, **fields) -> McpEntry:
    found = {"id": "notion", "managedBy": "external", "url": fake.url}
    return McpEntry.model_validate({**found, **fields})


def target(server: McpEntry, given: values.McpValues | None = None) -> oauth.Target:
    made = oauth.target("draft", NAME, "root", server, given or values.McpValues())
    assert made is not None
    return made


async def drive(
    t: oauth.Target,
    server: McpEntry,
    folder: Path,
    fake: Fake | None,
    given: values.McpValues | None = None,
    person=None,
) -> list[tuple[str, dict]]:
    """Sign in, doing what a person does at the address they are given (by default: sign in)."""
    events = []
    async for event in signin.sign_in(t, server, given or values.McpValues(), folder):
        events.append(event)
        if event[0] == "url":
            if person:
                await person(event[1])
            else:
                assert fake
                await asyncio.to_thread(fake.browser, event[1]["authorizationUrl"])
    return events


def sign_in(fake: Fake, folder: Path, **fields) -> tuple[oauth.Target, list]:
    server = entry(fake, **fields)
    t = target(server)
    return t, asyncio.run(drive(t, server, folder, fake))


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def fails(coro) -> AppError:
    with pytest.raises(AppError) as caught:
        asyncio.run(coro)
    return caught.value
