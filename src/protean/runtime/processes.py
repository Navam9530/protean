"""Starting a program for a family and stopping it again with everything it started.

A program runs in its own session, so the whole group can be stopped: SIGTERM, a short grace, then
SIGKILL. Nothing may outlive a check, so every start goes through `running`, which stops the group
in a `finally`; `_sweep` is the backstop if Protean itself exits first.
"""

import asyncio
import atexit
import contextlib
import os
import signal
from collections import deque
from collections.abc import AsyncGenerator
from pathlib import Path

from protean import config

_live: set[asyncio.subprocess.Process] = set()  # started and not stopped yet


def _signal_group(proc: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    # the group is the leader's pid; its members can outlive the leader, so signal it regardless
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


async def start(command: list[str], **streams) -> asyncio.subprocess.Process:
    """Start `command` in its own session, so that `stop` ends it and everything it started."""
    proc = await asyncio.create_subprocess_exec(
        *command, start_new_session=True, **streams
    )
    _live.add(proc)
    return proc


def forget(proc: asyncio.subprocess.Process) -> None:
    """It ended by itself: what it left running (`docker compose up -d`) stays."""
    _live.discard(proc)


async def stop(proc: asyncio.subprocess.Process) -> None:
    """Stop the program and everything it started."""
    _signal_group(proc, signal.SIGTERM)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), config.STOP_GRACE)
    _signal_group(
        proc, signal.SIGKILL
    )  # whatever ignored SIGTERM, or outlived the leader
    await proc.wait()
    _live.discard(proc)


async def _read(stream: asyncio.StreamReader, tail: deque[str]) -> None:
    """Keep the last lines of the output (and, by reading it, keep the program from blocking)."""
    buffer = ""
    while chunk := await stream.read(4096):
        *lines, buffer = (buffer + chunk.decode(errors="replace")).split("\n")
        buffer = buffer[-1000:]
        tail.extend(line.rstrip()[:500] for line in lines if line.strip())
    if buffer.strip():
        tail.append(buffer.strip()[:500])


@contextlib.asynccontextmanager
async def running(
    command: list[str], cwd: Path, env: dict[str, str]
) -> AsyncGenerator[tuple[asyncio.subprocess.Process, deque[str]]]:
    """Start `command` and give back the process and the last lines of its output (stdout and
    stderr together). stdin is closed, so a program that wants to ask something fails at once
    instead of waiting for an answer."""
    tail: deque[str] = deque(maxlen=config.STDERR_LINES)
    proc = await start(
        command,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert proc.stdout
    reader = asyncio.create_task(_read(proc.stdout, tail))
    try:
        yield proc, tail
    finally:
        await stop(proc)
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


@atexit.register
def _sweep() -> None:
    for proc in list(_live):
        _signal_group(proc, signal.SIGKILL)
