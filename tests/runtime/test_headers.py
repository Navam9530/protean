"""The headers of an http MCP server: the values of clientHeaders, and the headersHelper's over them."""

import asyncio
import os
import time
from pathlib import Path

import pytest
from helpers import alive

from protean import config
from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime.mcp import headers
from protean.runtime.mcp.failure import Failure


def entry(**fields) -> McpEntry:
    base = {"id": "docs", "managedBy": "external", "url": "https://x/mcp"}
    return McpEntry.model_validate({**base, **fields})


def helper(command: str, folder: Path) -> dict[str, str]:
    return asyncio.run(headers.run_helper(command, folder))


def failure(command: str, folder: Path) -> Failure:
    with pytest.raises(Failure) as caught:
        helper(command, folder)
    assert caught.value.field == "headersHelper"
    return caught.value


# ---- putting the headers together --------------------------------------------------------------------


def test_the_helper_replaces_a_static_header_of_the_same_name_in_any_case() -> None:
    merged = headers.merge(
        {"X-Tenant": "acme", "authorization": "Bearer old"},
        {"Authorization": "Bearer new"},
    )
    assert merged == {"X-Tenant": "acme", "Authorization": "Bearer new"}


def test_the_other_static_headers_are_still_sent() -> None:
    assert headers.merge({"A": "1"}, {"B": "2"}) == {"A": "1", "B": "2"}


@pytest.mark.parametrize("name", ["Authorization", "authorization", "AUTHORIZATION"])
def test_an_authorization_header_is_found_in_any_case(name: str) -> None:
    assert headers.has_authorization({name: "x"})
    assert not headers.has_authorization({"X-Authorization-Id": "x"})


def test_only_the_names_listed_with_a_value_are_sent(tmp_path: Path) -> None:
    server = entry(clientHeaders=["A", "B", "C"])
    given = values.McpValues(client_headers={"A": "1", "B": "2", "Other": "3"})
    got = asyncio.run(headers.assemble(server, given, tmp_path))
    assert got == {"A": "1", "B": "2"}


def test_assembled_headers_are_the_values_with_the_helper_over_them(
    tmp_path: Path,
) -> None:
    server = entry(
        clientHeaders=["X-Tenant", "Authorization"],
        headersHelper="""printf '{"authorization": "Bearer fresh"}'""",
    )
    given = values.McpValues(
        client_headers={"X-Tenant": "acme", "Authorization": "Bearer stale"}
    )
    got = asyncio.run(headers.assemble(server, given, tmp_path))
    assert got == {"X-Tenant": "acme", "authorization": "Bearer fresh"}


# ---- running the helper -------------------------------------------------------------------------------


def test_the_helper_prints_headers(tmp_path: Path) -> None:
    assert helper("""printf '{"X-A": "1", "X-B": "2"}'""", tmp_path) == {
        "X-A": "1",
        "X-B": "2",
    }


def test_the_helper_may_print_nothing_to_add(tmp_path: Path) -> None:
    assert helper("echo '{}'", tmp_path) == {}


def test_the_helper_runs_in_the_folder_it_is_given(tmp_path: Path) -> None:
    got = helper("""printf '{"X-Dir": "%s"}' "$(pwd)" """, tmp_path)
    assert os.path.realpath(got["X-Dir"]) == os.path.realpath(tmp_path)


def test_the_helper_gets_the_environment_of_the_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_TOKEN", "abc123")
    got = helper("""printf '{"Authorization": "Bearer %s"}' "$MY_TOKEN" """, tmp_path)
    assert got == {"Authorization": "Bearer abc123"}


def test_a_helper_that_fails_shows_its_last_output(tmp_path: Path) -> None:
    failed = failure("echo 'login expired' >&2; exit 3", tmp_path)
    assert (
        failed.message == "The command exited with code 3.\nLast output:\nlogin expired"
    )


def test_a_helper_that_takes_too_long_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "HEADERS_HELPER_TIMEOUT", 0.3)
    pidfile = tmp_path / "pid"
    started = time.monotonic()
    failed = failure(f"echo $$ > {pidfile}; sleep 30", tmp_path)
    assert failed.message == "The command did not finish within 0.3 s."
    assert time.monotonic() - started < 5
    assert not alive(int(pidfile.read_text()))


@pytest.mark.parametrize(
    ("printed", "message"),
    [
        ("secret-token-123", "The command must print one JSON object"),
        ("[1, 2]", "The command must print one JSON object"),
        ('{"bad name": "x"}', "“bad name” is not a valid header name."),
        ('{"X-A": 5}', "The value of X-A must be text."),
        ('{"X-A": "a\\nb"}', "The value of X-A has a line break in it."),
    ],
)
def test_what_is_not_a_json_object_of_headers_is_refused(
    tmp_path: Path, printed: str, message: str
) -> None:
    failed = failure(f"printf '%s' '{printed}'", tmp_path)
    assert failed.message.startswith(message)
    assert "secret-token-123" not in failed.message  # what it printed is never shown


def test_a_command_with_a_syntax_error_is_told_so(tmp_path: Path) -> None:
    assert failure("echo (", tmp_path).message.startswith("Shell syntax error")


def test_a_program_that_is_not_there_is_told_so(tmp_path: Path) -> None:
    assert (
        failure("no-such-program-here --token", tmp_path).message
        == "`no-such-program-here` was not found on PATH."
    )
