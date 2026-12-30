"""Background commands: `bash` with `background`. Each runs in a process group of its own with no
time limit, and the newest of its output is kept in the chat's jobs/<id>.log, however much there
is. All of them die with Protean."""

import asyncio
import contextlib
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from protean import config
from protean.runtime import bash, processes

log = logging.getLogger(__name__)

ID = re.compile(r"job-(\d+)")
_CUT = b"[Earlier output left out]\n"


@dataclass
class Job:
    id: str
    agent: str  # the instance that started it
    command: str
    log: Path
    started: float = field(default_factory=time.monotonic)
    seconds: float = 0  # how long it ran, once ended
    exit_code: int | None = None
    stopped: bool = False  # it was stopped, so it did not end by itself
    task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


def path(folder: Path, job_id: str) -> Path:
    """The log of a job of the chat in `folder`."""
    return folder / "jobs" / f"{job_id}.log"


def start(
    folder: Path,
    agent: str,
    command: str,
    env: dict[str, str],
    ended: Callable[[Job], None],
) -> Job:
    """Start `command` for the instance `agent` of the chat in `folder`; `ended` hears when it is
    over, however it ended."""
    logs = folder / "jobs"
    logs.mkdir(exist_ok=True)
    numbers = [int(m[1]) for p in logs.iterdir() if (m := ID.fullmatch(p.stem))]
    job_id = f"job-{max(numbers, default=0) + 1}"
    job = Job(job_id, agent, command, path(folder, job_id))
    job.log.touch()  # its number is taken before the next one is chosen
    job.task = asyncio.create_task(_run(job, env))
    job.task.add_done_callback(lambda _: ended(job))
    return job


async def stop(job: Job) -> None:
    """Stop the command and everything it started."""
    if job.running:
        assert job.task
        job.stopped = True
        job.task.cancel()
        await asyncio.wait([job.task])


async def _run(job: Job, env: dict[str, str]) -> None:
    loop = asyncio.get_running_loop()
    kept = _Log(job.log)
    read, write = os.pipe()
    try:
        try:
            proc = await processes.start(
                [bash.SHELL, "-c", job.command],
                cwd=Path.home(),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=write,
                stderr=write,
            )
        finally:
            os.close(write)
        ended = bash.follow(read, kept.add)
        try:
            await proc.wait()
        except asyncio.CancelledError:
            await processes.stop(proc)
            raise
        processes.forget(proc)
        code = proc.returncode
        assert code is not None
        job.exit_code = 128 - code if code < 0 else code  # a signal, as a shell says it
        await asyncio.wait([ended], timeout=config.DRAIN_SECONDS)
    except OSError as exc:
        log.exception("A background command could not be run")
        kept.add(f"It could not be run: {exc}\n".encode())
        job.exit_code = 127
    finally:
        loop.remove_reader(read)
        os.close(read)
        kept.close()
        job.seconds = time.monotonic() - job.started


class _Log:
    """The newest JOB_LOG_LIMIT bytes of the output, in the file: added to every so often, and cut
    back when it has grown half as large again, so a command that floods costs little."""

    def __init__(self, file: Path) -> None:
        self.file = file
        self.tail = bytearray()  # the newest bytes
        self.total = 0  # received
        self.written = 0  # of those, in the file or left out of it
        self.size = 0  # of the file
        self.timer: asyncio.TimerHandle | None = None

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        self.tail += chunk
        if len(self.tail) > 2 * config.JOB_LOG_LIMIT:
            del self.tail[: len(self.tail) - config.JOB_LOG_LIMIT]
        if self.timer is None:
            loop = asyncio.get_running_loop()
            self.timer = loop.call_later(config.JOB_LOG_SECONDS, self.write)

    def write(self, *, last: bool = False) -> None:
        self.timer = None
        new, self.written = self.total - self.written, self.total
        limit = config.JOB_LOG_LIMIT
        most = limit if last else limit * 3 // 2
        with contextlib.suppress(OSError):  # a full disk must not stop the command
            if new <= len(self.tail) and self.size + new <= most:
                if new:
                    with self.file.open("ab") as out:
                        out.write(self.tail[-new:])
                    self.size += new
                return
            kept = bytes(self.tail[-limit:])
            if len(kept) < self.total:
                kept = _CUT + kept
            fresh = self.file.with_name(f"{self.file.name}.new")
            fresh.write_bytes(kept)  # a reader of the log never sees it half written
            fresh.replace(self.file)
            self.size = len(kept)

    def close(self) -> None:
        if self.timer:
            self.timer.cancel()
        self.write(last=True)
