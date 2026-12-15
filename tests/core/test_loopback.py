"""The listener for the browser coming back after a sign-in (MCP servers and ChatGPT both end this way)."""

import asyncio
import contextlib
import http.client
import socket
from collections.abc import AsyncIterator

import pytest

from protean.core import loopback
from protean.core.errors import BUSY, AppError

PATH = "/auth/callback"


@contextlib.asynccontextmanager
async def listening(
    port: int | None = None,
) -> AsyncIterator[tuple[int, list[dict[str, str]]]]:
    """The listener, up for the length of the block: its port, and what it was given."""
    given: list[dict[str, str]] = []
    server, bound = await loopback.listen(PATH, port, given.append)
    try:
        yield bound, given
    finally:
        server.close()
        await server.wait_closed()


def ask(
    port: int,
    target: str = f"{PATH}?code=c-1&state=s-1",
    *,
    method: str = "GET",
    host: str | None = None,
) -> tuple[int, str, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, target, headers={"Host": host or f"127.0.0.1:{port}"})
        answer = conn.getresponse()
        return (
            answer.status,
            answer.read().decode(),
            {k.lower(): v for k, v in answer.getheaders()},
        )
    finally:
        conn.close()


async def asking(*args, **kwargs) -> tuple[int, str, dict[str, str]]:
    return await asyncio.to_thread(ask, *args, **kwargs)


def test_the_browser_coming_back_is_given_to_the_sign_in_and_thanked() -> None:
    async def go():
        async with listening() as (port, given):
            status, page, headers = await asking(
                port, f"{PATH}?code=c-1&state=s%201&client_id=x"
            )
            return status, page, headers, given

    status, page, headers, given = asyncio.run(go())
    assert status == 200 and "You can close this tab." in page
    assert given == [{"code": "c-1", "state": "s 1", "client_id": "x"}]
    assert headers["cache-control"] == "no-store"  # an answer is never kept
    assert headers["referrer-policy"] == "no-referrer"  # nor passed on in a Referer


@pytest.mark.parametrize("name", ["127.0.0.1", "localhost", "[::1]"])
def test_every_name_of_this_machine_is_accepted(name: str) -> None:
    async def go():
        async with listening() as (port, given):
            status, _, _ = await asking(port, host=f"{name}:{port}")
            return status, given

    status, given = asyncio.run(go())
    assert status == 200 and len(given) == 1


def test_what_is_not_the_browser_coming_back_is_turned_away() -> None:
    async def go():
        async with listening() as (port, given):
            return [
                (await asking(port, "/other?code=x"))[0],
                (await asking(port, method="POST"))[0],
                (await asking(port, host="evil.example"))[0],  # no port, not our name
                (await asking(port, host=f"evil.example:{port}"))[0],  # a rebound name
                (await asking(port, host="127.0.0.1:1"))[0],  # another port
            ], given

    seen, given = asyncio.run(go())
    assert seen == [404, 404, 421, 421, 421]
    assert given == []  # none of them was taken for the answer


def send_junk(port: int, junk: bytes) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        raw.sendall(junk)
        raw.settimeout(5)
        with contextlib.suppress(OSError):
            raw.recv(1024)  # the listener closes: nothing, or a reply that is not read


def test_garbage_is_ignored_and_the_listener_goes_on() -> None:
    async def go():
        async with listening() as (port, given):
            for junk in (b"\x00\x01\x02\r\n\r\n", b"GET\r\n\r\n", b"just text\r\n\r\n"):
                await asyncio.to_thread(send_junk, port, junk)
            status, _, _ = await asking(port)
            return status, given

    status, given = asyncio.run(go())
    assert status == 200 and len(given) == 1  # only the real request was given on


def test_it_listens_on_this_machine_only_and_any_free_port_is_taken_when_none_is_asked() -> (
    None
):
    async def go():
        server, port = await loopback.listen(PATH, None, lambda _: None)
        try:
            return port, server.sockets[0].getsockname()[0]
        finally:
            server.close()
            await server.wait_closed()

    port, bound = asyncio.run(go())
    assert port > 0 and bound == "127.0.0.1"


def test_a_port_that_is_asked_for_is_the_one_listened_on() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        wanted = probe.getsockname()[1]

    async def go():
        async with listening(wanted) as (port, _):
            return port

    assert asyncio.run(go()) == wanted


def test_a_port_that_is_taken_is_said_so() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        with pytest.raises(AppError) as caught:
            asyncio.run(loopback.listen(PATH, port, lambda _: None))
    assert (caught.value.status_code, caught.value.code) == (409, BUSY)
    assert caught.value.message == (
        f"Port {port} is in use. Free it, or choose another callback port."
    )


def test_closing_frees_the_port() -> None:
    async def go():
        async with listening() as (port, _):
            await asking(port)
        return port

    port = asyncio.run(go())
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
