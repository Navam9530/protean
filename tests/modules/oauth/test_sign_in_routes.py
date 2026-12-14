"""The endpoints for signing in to an MCP server: status, the sign-in stream, a pasted address, and
signing out. The stream is tried against a real server of the app, as the browser's editor uses it."""

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
import uvicorn
from helpers import family, free_port
from oauth_fake import Fake

from protean import config
from protean.app import create_app
from protean.core.storage import write_json_atomic
from protean.runtime import oauth, signin

NAME = "me_crew"


def entry(url: str, **fields) -> dict:
    return {"id": "docs", "managedBy": "external", "url": url, **fields}


def make_draft(url: str, scope: str = "draft", **fields) -> Path:
    fam = family()
    fam["agents"]["mcps"] = [entry(url, **fields)]
    folder = (config.DRAFTS_DIR if scope == "draft" else config.FAMILIES_DIR) / NAME
    folder.mkdir(parents=True, exist_ok=True)
    write_json_atomic(folder / "family.json", fam)
    return folder


def where(scope: str = "draft", agent: str = "lead", mcp: str = "docs") -> str:
    return f"/api/oauth/{scope}/{NAME}/{agent}/{mcp}"


@pytest.fixture
def fake(home) -> Iterator[Fake]:
    with Fake() as served:
        yield served


@pytest.fixture
def live(home) -> Iterator[str]:
    """The app on a real port, since a sign-in is a stream that must be read while it goes on."""
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the app did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


def events(response: httpx2.Response, person) -> list[tuple[str, dict]]:
    """Read a stream to its end, doing `person` at the address of each `url` event."""
    found: list[tuple[str, dict]] = []
    name = ""
    for line in response.iter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            data = json.loads(line.removeprefix("data: "))
            found.append((name, data))
            if name == "url":
                person(data)
    return found


# ---- status, on the test client --------------------------------------------------------------------------------


def test_a_server_that_was_never_signed_in_to(client, fake) -> None:
    make_draft(fake.url)
    got = client.get(where()).json()
    assert got == {"state": "signed-out", "scope": None, "expiresAt": None}


def test_the_status_of_a_saved_family_works_too(client, fake) -> None:
    make_draft(fake.url, "family")
    assert client.get(where("family")).json()["state"] == "signed-out"


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/api/oauth/draft/me_nope/lead/docs", 404),
        (f"/api/oauth/draft/{NAME}/ghost/docs", 404),
        (f"/api/oauth/draft/{NAME}/lead/ghost", 404),
        (f"/api/oauth/other/{NAME}/lead/docs", 422),
    ],
)
def test_an_entry_that_is_not_there(client, fake, path: str, status: int) -> None:
    make_draft(fake.url)
    assert client.get(path).status_code == status


def test_a_stdio_server_has_nothing_to_sign_in_to(client, home) -> None:
    fam = family()
    fam["agents"]["mcps"] = [
        {"id": "docs", "managedBy": "harness", "transport": "stdio", "command": "x"}
    ]
    folder = config.DRAFTS_DIR / NAME
    folder.mkdir(parents=True)
    write_json_atomic(folder / "family.json", fam)
    got = client.get(where())
    assert got.status_code == 422
    assert got.json()["error"]["message"] == (
        "This server has no address, so there is nothing to sign in to."
    )


# ---- a sign-in, through the app ---------------------------------------------------------------------------------


def test_signing_in_and_out_through_the_app(live, fake) -> None:
    make_draft(fake.url)
    with httpx2.stream("POST", live + where() + "/sign-in", timeout=30) as stream:
        got = events(stream, lambda url: fake.browser(url["authorizationUrl"]))
    assert [name for name, _ in got] == ["url", "done"]
    assert got[0][1]["scope"] is None and got[0][1]["redirectUri"].startswith(
        "http://localhost:"
    )
    assert got[1][1]["state"] == "signed-in" and got[1][1]["tools"] == 1

    status = httpx2.get(live + where()).json()
    assert status["state"] == "signed-in" and status["expiresAt"] > time.time()

    refresh = next(iter(fake.refresh))
    assert httpx2.delete(live + where()).status_code == 204
    assert fake.revoked == [refresh]
    assert httpx2.get(live + where()).json()["state"] == "signed-out"


def test_the_address_the_browser_ended_at_can_be_pasted_through_the_app(
    live, fake
) -> None:
    make_draft(fake.url)

    def far_away(url: dict) -> None:
        out = httpx2.get(url["authorizationUrl"], follow_redirects=False)
        sent = httpx2.post(
            live + where() + "/callback", json={"url": out.headers["location"]}
        )
        assert sent.status_code == 204

    with httpx2.stream("POST", live + where() + "/sign-in", timeout=30) as stream:
        got = events(stream, far_away)
    assert got[-1][0] == "done"


def test_a_paste_that_is_not_an_address_the_browser_ended_at(live, fake) -> None:
    make_draft(fake.url)

    def wrong(_: dict) -> None:
        sent = httpx2.post(
            live + where() + "/callback", json={"url": "https://example.com"}
        )
        assert sent.status_code == 422
        httpx2.post(
            live + where() + "/callback",
            json={"url": "http://localhost:1/callback?error=access_denied"},
        )

    with httpx2.stream("POST", live + where() + "/sign-in", timeout=30) as stream:
        got = events(stream, wrong)
    assert got[-1] == (
        "error",
        {
            "code": "sign_in_failed",
            "message": "The sign-in server refused: access_denied",
        },
    )


def test_a_paste_with_no_sign_in_going_on(client, fake) -> None:
    make_draft(fake.url)
    sent = client.post(
        where() + "/callback", json={"url": "http://localhost:1/callback?code=x"}
    )
    assert sent.status_code == 404


def test_signing_out_while_a_sign_in_goes_on_is_refused(live, fake) -> None:
    make_draft(fake.url)

    def meanwhile(url: dict) -> None:
        assert httpx2.delete(live + where()).status_code == 409
        fake.browser(url["authorizationUrl"])

    with httpx2.stream("POST", live + where() + "/sign-in", timeout=30) as stream:
        got = events(stream, meanwhile)
    assert got[-1][0] == "done"


def test_a_server_already_being_signed_in_to_is_busy(live, fake) -> None:
    make_draft(fake.url)

    def again(url: dict) -> None:
        with httpx2.stream("POST", live + where() + "/sign-in", timeout=30) as second:
            got = events(second, lambda _: None)
        assert got == [
            (
                "error",
                {
                    "code": "busy",
                    "message": "This server is already being signed in to.",
                },
            )
        ]
        fake.browser(url["authorizationUrl"])

    with httpx2.stream("POST", live + where() + "/sign-in", timeout=30) as stream:
        assert events(stream, again)[-1][0] == "done"
    assert not signin._open


def test_a_closed_stream_ends_the_sign_in(live, fake) -> None:
    make_draft(fake.url)
    with httpx2.stream("POST", live + where() + "/sign-in", timeout=30) as stream:
        for line in stream.iter_lines():
            if line.startswith("event: url"):
                break  # the browser's tab was closed: the stream with it
    deadline = time.monotonic() + 5
    while signin._open and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not signin._open
    assert (
        oauth.status(
            oauth.target("draft", NAME, "lead", oauth_entry(fake), values_none())
        )["state"]
        == "signed-out"
    )


def oauth_entry(fake: Fake):
    from protean.family.schemas import McpEntry

    return McpEntry.model_validate(entry(fake.url))


def values_none():
    from protean.family import values

    return values.McpValues()
