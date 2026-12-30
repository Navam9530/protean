"""The bash tool, run for real in a home of the test's own."""

import asyncio
import base64
import os
import time
from pathlib import Path

import pytest

from protean.runtime import bash

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)
SEES = frozenset({"image/png", "application/pdf"})


@pytest.fixture(autouse=True)
def user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def run(
    command: str, *, takes: frozenset[str] = SEES, timeout: float = 10
) -> bash.Outcome:
    made = bash.Command(command, env=dict(os.environ), timeout=timeout, takes=takes)
    return asyncio.run(made.run())


def test_output_comes_with_the_exit_code_from_the_home_folder(user_home: Path) -> None:
    assert run("pwd").text == str(user_home.resolve())
    failed = run("echo out; echo err >&2; exit 4")
    assert (failed.status, failed.exit_code) == ("error", 4)
    assert set(failed.text.split("\n")) == {"out", "err", "Exit code 4"}
    assert run("true").text == "(no output)"


def test_a_command_that_moves_is_told_the_next_starts_at_home(user_home: Path) -> None:
    (user_home / "sub").mkdir()
    assert run("cd sub").text == f"Shell cwd was reset to {user_home.resolve()}"
    assert run("cd sub && cd ..").text == "(no output)"


def test_a_command_over_its_time_limit_is_stopped_with_what_it_said() -> None:
    began = time.monotonic()
    got = run("echo begun; sleep 30", timeout=0.5)
    assert (
        time.monotonic() - began < 5 and got.status == "error" and got.exit_code is None
    )
    assert got.text == "begun\nCommand timed out after 0.5 s and was stopped."


def test_stopping_kills_what_it_started_and_keeps_the_output(user_home: Path) -> None:
    async def go() -> bash.Outcome:
        made = bash.Command(
            "echo begun; sh -c 'sleep 0.7; touch late' & sleep 30",
            env=dict(os.environ),
            timeout=30,
            takes=SEES,
        )
        task = asyncio.create_task(made.run())
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.8)
        return made.stopped()

    got = asyncio.run(go())
    assert got.status == "interrupted" and got.text.startswith("begun\n")
    assert not (user_home / "late").exists()


def test_what_a_command_leaves_running_is_not_waited_for(user_home: Path) -> None:
    began = time.monotonic()
    got = run("(sleep 0.5; touch later) > /dev/null 2>&1 & echo left")
    assert got.text == "left" and time.monotonic() - began < 0.5
    time.sleep(0.8)
    assert (user_home / "later").exists()  # it went on


def test_an_image_or_pdf_alone_is_given_to_a_model_that_takes_it(
    user_home: Path,
) -> None:
    (user_home / "dot.png").write_bytes(PNG)
    got = run("cat dot.png")
    assert (
        got.media == (("image/png", PNG),) and got.text == "Image attached (PNG, 1 KB)"
    )
    assert run("printf 'data:image/png;base64,'; base64 -w0 dot.png").media == (
        ("image/png", PNG),
    )
    assert run("printf '%%PDF-1.7 x'").media == (("application/pdf", b"%PDF-1.7 x"),)
    assert (
        run("cat dot.png", takes=frozenset()).text
        == "This is a PNG image; you can't view images."
    )
    assert (
        run("printf '%%PDF-1.7'", takes=frozenset()).text
        == "This is a PDF; you can't read PDFs."
    )
    mixed = run("echo here; cat dot.png")
    assert not mixed.media and mixed.text.startswith("here\n")


def test_an_image_over_the_limit_is_not_attached(
    user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("protean.config.MEDIA_LIMIT", 10)
    (user_home / "dot.png").write_bytes(PNG)
    got = run("cat dot.png")
    assert not got.media and "make it smaller first" in got.text


def test_long_output_keeps_its_head_and_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = bash.Output(20)
    for chunk in (b"0123456789", b"x" * 100, b"abcdefghij"):
        kept.add(chunk)
    assert kept.text() == "0123456789\n\n[... 100 bytes left out ...]\n\nabcdefghij"
    assert len(kept.head) + len(kept.tail) <= 30
