"""Starting a program and stopping it with everything it started."""

import asyncio
import os
import signal
import sys
import textwrap
import time
from pathlib import Path

import pytest
from helpers import alive

from protean import config
from protean.runtime import processes


async def until(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.02)


def python(code: str) -> list[str]:
    return [sys.executable, "-c", textwrap.dedent(code)]


def test_the_last_lines_of_the_output_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "STDERR_LINES", 3)
    code = """
        import sys
        for i in range(10):
            print("line", i, file=sys.stderr if i % 2 else sys.stdout, flush=True)
    """

    async def go() -> list[str]:
        async with processes.running(python(code), tmp_path, dict(os.environ)) as (
            proc,
            tail,
        ):
            await proc.wait()
            await until(lambda: "line 9" in tail)
            return list(tail)

    assert asyncio.run(go()) == ["line 7", "line 8", "line 9"]


def test_the_program_runs_in_the_folder_and_with_the_environment_it_is_given(
    tmp_path: Path,
) -> None:
    code = "import os; print(os.getcwd(), os.environ['FROM_THE_FAMILY'], flush=True)"

    async def go() -> str:
        env = {**os.environ, "FROM_THE_FAMILY": "yes"}
        async with processes.running(python(code), tmp_path, env) as (_, tail):
            await until(lambda: bool(tail))
            return tail[0]

    assert asyncio.run(go()) == f"{tmp_path.resolve()} yes"


def test_stdin_is_closed_so_a_program_that_wants_an_answer_fails_at_once(
    tmp_path: Path,
) -> None:
    code = "import sys; print('asked:', repr(sys.stdin.read()), flush=True)"

    async def go() -> list[str]:
        async with processes.running(python(code), tmp_path, dict(os.environ)) as (
            proc,
            tail,
        ):
            await asyncio.wait_for(proc.wait(), 5)
            await until(lambda: bool(tail))
            return list(tail)

    assert asyncio.run(go()) == ["asked: ''"]


def test_everything_the_program_started_is_stopped_with_it(tmp_path: Path) -> None:
    code = """
        import subprocess, time
        child = subprocess.Popen(["sleep", "60"])
        print(child.pid, flush=True)
        time.sleep(60)
    """

    async def go() -> tuple[int, int]:
        async with processes.running(python(code), tmp_path, dict(os.environ)) as (
            proc,
            tail,
        ):
            await until(lambda: bool(tail))
            grandchild = int(tail[0])
            assert alive(grandchild) and alive(proc.pid)
            return proc.pid, grandchild

    leader, grandchild = asyncio.run(go())
    deadline = time.monotonic() + 3
    while (alive(leader) or alive(grandchild)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(leader) and not alive(grandchild)
    assert not processes._live


def test_a_program_that_ignores_sigterm_is_killed_after_the_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "STOP_GRACE", 0.3)
    code = """
        import signal, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        print("ready", flush=True)
        time.sleep(60)
    """

    async def go() -> tuple[int | None, float]:
        async with processes.running(python(code), tmp_path, dict(os.environ)) as (
            proc,
            tail,
        ):
            await until(lambda: bool(tail))
            started = time.monotonic()
        return proc.returncode, time.monotonic() - started

    code_, seconds = asyncio.run(go())
    assert code_ == -signal.SIGKILL and 0.3 <= seconds < 3


def test_a_program_that_already_exited_is_fine_to_stop(tmp_path: Path) -> None:
    async def go() -> int | None:
        async with processes.running(
            python("print('bye')"), tmp_path, dict(os.environ)
        ) as (proc, _):
            await proc.wait()
        return proc.returncode

    assert asyncio.run(go()) == 0


def test_the_sweep_at_exit_kills_what_is_still_running(tmp_path: Path) -> None:
    async def go() -> int | None:
        async with processes.running(
            python("import time; time.sleep(60)"), tmp_path, dict(os.environ)
        ) as (proc, _):
            processes._sweep()
            await asyncio.wait_for(proc.wait(), 5)
            return proc.returncode

    assert asyncio.run(go()) == -signal.SIGKILL
