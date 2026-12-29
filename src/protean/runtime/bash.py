"""One command of the bash tool: a fresh shell in the home folder, its output kept as it comes (the
head and the tail of a long one), an image or PDF it prints recognised, and stopped with everything
it started when the time limit passes or the chat is stopped."""

import asyncio
import base64
import codecs
import contextlib
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from protean import config
from protean.providers.adapter import PDF
from protean.runtime import processes

SHELL = shutil.which("bash") or "/bin/sh"
# The command runs through `eval`, so that its own `exit` still reaches the trap, which notes
# where the shell ended up. The command and the note's file are arguments, never part of the script.
_SCRIPT = (
    "__cwd=$2; trap 'pwd -P >| \"$__cwd\" 2>/dev/null' EXIT; "
    '__command=$1; set --; eval "$__command"'
)
_DATA_URL = re.compile(rb"data:image/(?:png|jpeg|gif|webp);base64,([A-Za-z0-9+/=\s]+)")
_STDOUT_KEPT = config.MEDIA_LIMIT * 4 // 3 + 100_000  # room for a data address of one


def media_type(data: bytes | bytearray) -> str | None:
    """The image or PDF type the bytes begin like, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return PDF
    return None


def _printed_media(stdout: bytes) -> tuple[str, bytes] | None:
    """The image or PDF the output is, when it is nothing else: its bytes, or a data address."""
    if kind := media_type(stdout):
        return kind, stdout
    if found := _DATA_URL.fullmatch(stdout.strip()):
        with contextlib.suppress(ValueError):
            data = base64.b64decode(found[1])
            if kind := media_type(data):
                return kind, data
    return None


def _size(count: int) -> str:
    return (
        f"{max(1, round(count / 1024))} KB"
        if count < 1_000_000
        else f"{count / 1e6:.1f} MB"
    )


class Output:
    """What was printed: its head and its tail, up to `limit` bytes, however much there is."""

    def __init__(self, limit: int = config.OUTPUT_LIMIT) -> None:
        self.half = limit // 2
        self.head = bytearray()
        self.tail = bytearray()
        self.size = 0
        self.lines = 0

    def add(self, chunk: bytes) -> None:
        self.size += len(chunk)
        self.lines += chunk.count(b"\n")
        room = self.half - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        self.tail += chunk
        if len(self.tail) > 2 * self.half:
            del self.tail[: len(self.tail) - self.half]

    def text(self) -> str:
        tail = self.tail[-self.half :]
        gone = self.size - len(self.head) - len(tail)
        if gone <= 0:
            return (self.head + tail).decode(errors="replace")
        head, end = self.head.decode(errors="replace"), tail.decode(errors="replace")
        return f"{head}\n\n[... {gone} bytes left out ...]\n\n{end}"

    def last(self, chars: int) -> str:
        return (self.head + self.tail)[-chars:].decode(errors="replace")


@dataclass(frozen=True)
class Outcome:
    text: str
    status: Literal["ok", "error", "interrupted"]
    exit_code: int | None = None
    media: tuple[str, bytes] | None = None  # its type and bytes


class Command:
    def __init__(
        self,
        command: str,
        *,
        env: dict[str, str],
        timeout: float,
        takes: frozenset[str],
        on_output: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.command = command
        self.env = env
        self.timeout = timeout
        self.takes = takes  # the images and documents the model can be sent
        self.on_output = on_output
        self.started = time.monotonic()
        self.output = Output()  # stdout and stderr, as they came
        self.errors = Output(10_000)  # stderr alone, to show beside an image
        self.stdout = bytearray()  # stdout alone, to see whether it is an image
        self.timed_out = False
        self.exit_code: int | None = None
        self.ended_in: str | None = None
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    async def run(self) -> Outcome:
        with tempfile.TemporaryDirectory(prefix="protean-bash-") as folder:
            note = Path(folder) / "cwd"
            await self._run(note)
            with contextlib.suppress(OSError):
                self.ended_in = note.read_text(errors="replace").strip() or None
        return self._outcome()

    async def _run(self, note: Path) -> None:
        loop = asyncio.get_running_loop()
        out_read, out_write = os.pipe()
        err_read, err_write = os.pipe()
        ends: list[asyncio.Future[None]] = []
        try:
            try:
                proc = await processes.start(
                    [SHELL, "-c", _SCRIPT, "bash", self.command, str(note)],
                    cwd=Path.home(),
                    env=self.env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=out_write,
                    stderr=err_write,
                )
            finally:
                os.close(out_write)
                os.close(err_write)
            ends = [
                _follow(out_read, lambda chunk: self._received(chunk, error=False)),
                _follow(err_read, lambda chunk: self._received(chunk, error=True)),
            ]
            try:
                await asyncio.wait_for(proc.wait(), self.timeout)
            except TimeoutError:
                self.timed_out = True
                await processes.stop(proc)
            except asyncio.CancelledError:
                await processes.stop(proc)
                raise
            else:
                processes.forget(proc)
                self.exit_code = proc.returncode
            # a child the command left behind may hold the pipes open: it is not waited for
            await asyncio.wait(ends, timeout=config.DRAIN_SECONDS)
        finally:
            for fd in (out_read, err_read):
                loop.remove_reader(fd)
                os.close(fd)

    def _received(self, chunk: bytes, *, error: bool) -> None:
        self.output.add(chunk)
        if error:
            self.errors.add(chunk)
        elif len(self.stdout) <= _STDOUT_KEPT:
            self.stdout += chunk[: _STDOUT_KEPT + 1 - len(self.stdout)]
        if (
            error or not self._picture()
        ):  # the bytes of a picture mean nothing on a screen
            self.on_output(self._decoder.decode(chunk))

    def shown(self, chars: int) -> str:
        """The end of the output so far, for someone who starts watching now."""
        return "" if self._picture() else self.output.last(chars)

    def _picture(self) -> bool:
        return bool(media_type(self.stdout)) or self.stdout.startswith(b"data:image/")

    def stopped(self) -> Outcome:
        """What there is of a command that was stopped."""
        return self._outcome(stopped=True)

    def _outcome(self, *, stopped: bool = False) -> Outcome:
        text, media = self.output.text(), None
        if not stopped and (found := _printed_media(bytes(self.stdout))):
            text, media = self._media(*found)
            if self.errors.size:
                text = f"{text}\n{self.errors.text()}"
        code = self.exit_code
        if code is not None and code < 0:
            code = 128 - code  # killed by a signal, as a shell says it
        notes, status = [], "ok"
        if stopped:
            notes.append("The command was stopped before it finished.")
            status = "interrupted"
        elif self.timed_out:
            notes.append(f"Command timed out after {self.timeout:g} s and was stopped.")
            status = "error"
        elif code:
            notes.append(f"Exit code {code}")
            status = "error"
        home = os.path.realpath(Path.home())
        if self.ended_in and os.path.realpath(self.ended_in) != home:
            notes.append(f"Shell cwd was reset to {home}")
        said = "\n".join(part for part in [text.rstrip("\n"), *notes] if part)
        return Outcome(said or "(no output)", status, code, media)

    def _media(self, kind: str, data: bytes) -> tuple[str, tuple[str, bytes] | None]:
        """What the result says of an image or PDF, and the file when the model is to get it."""
        pdf = kind == PDF
        name = "PDF" if pdf else {"image/webp": "WebP"}.get(kind, kind[6:].upper())
        what = "a PDF" if pdf else f"a {name} image"
        if kind not in self.takes:
            cannot = "read PDFs" if pdf else "view images"
            return f"This is {what}; you can't {cannot}.", None
        if len(data) > config.MEDIA_LIMIT:
            limit = _size(config.MEDIA_LIMIT)
            return (
                f"This is {what} of {_size(len(data))}, over {limit}: make it smaller first.",
                None,
            )
        label = (
            f"PDF attached ({_size(len(data))})"
            if pdf
            else f"Image attached ({name}, {_size(len(data))})"
        )
        return label, (kind, data)


def _follow(fd: int, take: Callable[[bytes], None]) -> asyncio.Future[None]:
    """Hand on what arrives in the pipe; the future is done when its writers have closed it."""
    loop = asyncio.get_running_loop()
    ended = loop.create_future()
    os.set_blocking(fd, False)

    def ready() -> None:
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if chunk:
            take(chunk)
        else:
            loop.remove_reader(fd)
            if not ended.done():
                ended.set_result(None)

    loop.add_reader(fd, ready)
    return ended
