"""A family's hooks: commands run when something happens to an agent, given the event as JSON on
stdin (family/hook_events.py says what is in it). One marked `wait` holds the agent until it has
finished. The others run beside it, one at a time for each agent instance, in the order things
happened. What they print is ignored; each run is recorded for the screen.
"""

import asyncio
import json
import logging
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from protean import config
from protean.chat.schemas import EntryData, HookEndData, HookStartData
from protean.family.hook_events import EVENTS
from protean.family.schemas import Hook
from protean.runtime import processes, shell
from protean.runtime.environment import child_env

log = logging.getLogger(__name__)

TURNLESS = ("agentStart", "agentEnd")


@dataclass(frozen=True)
class HookSet:
    """An agent's hooks as they are now."""

    agent: str  # its id in the family
    folder: Path  # the family's
    hooks: tuple[Hook, ...]
    values: dict[str, dict[str, str]]  # by hook id, this device's


@dataclass(frozen=True)
class _Run:
    hook: Hook
    of: HookSet
    payload: bytes
    turn: int


class AgentHooks:
    """One agent instance's hooks and their runs."""

    def __init__(
        self,
        chat_id: str,
        instance: str,
        record: Callable[[int, EntryData], None],
        settled: Callable[[], None],
    ) -> None:
        self.chat_id = chat_id
        self.instance = instance
        self.record = record  # (turn, the entry)
        self.settled = settled  # called when the background has nothing left to run
        self.current: HookSet | None = None
        self.turn = 0
        self.since: float | None = None  # when it was started (agentStart)
        self.resumed = False
        self.begun = False  # started at least once since Protean was opened
        self.pending = 0  # queued or running in the background
        self._queue: asyncio.Queue[_Run] = asyncio.Queue()
        self._worker: asyncio.Task | None = None

    def use(self, hooks: HookSet, turn: int) -> None:
        self.current, self.turn = hooks, turn

    def listens(self, *events: str) -> bool:
        return bool(self.current) and any(h.event in events for h in self.current.hooks)

    async def fire(
        self, event: str, data: dict[str, Any], hold: list[_Run] | None = None
    ) -> None:
        """Run the hooks of `event`: those that wait are run now, in the listed order (or added to
        `hold`, to be run with `run_held`), the others queued."""
        for run in self._runs(event, data):
            if not run.hook.wait:
                self._later(run)
            elif hold is not None:
                hold.append(run)
            else:
                await self._safely(run)

    async def run_held(self, hold: list[_Run]) -> None:
        while hold:
            await self._safely(hold.pop(0))

    def queue_held(self, hold: list[_Run]) -> None:
        """Nothing is going to wait for them after all (the agent was stopped)."""
        while hold:
            self._later(hold.pop(0))

    def later(self, event: str, data: dict[str, Any]) -> None:
        """Run them all in the background, the waiting ones too: nothing is going to wait."""
        for run in self._runs(event, data):
            self._later(run)

    async def begin(self, ran_before: bool) -> None:
        """agentStart, if the instance is not started. It is resumed if it has been started since
        Protean was opened, or its history shows that it ran before that (`ran_before`)."""
        if self.since is None:
            self.resumed = ran_before or self.begun
            self.since, self.begun = time.monotonic(), True
            await self.fire("agentStart", {"resumed": self.resumed})

    def released(self, hooks: HookSet | None, turn: int, ran: bool) -> None:
        """agentEnd for an instance that is gone for good. One not started since Protean was
        opened, but which ran before that, is told too."""
        if self.since is not None:
            self.end("released")
        elif hooks and ran and not self.begun:
            self.use(hooks, turn)
            data = {"resumed": True, "reason": "released", "duration_ms": 0}
            self.later("agentEnd", data)

    def end(self, reason: str) -> None:
        """agentEnd, if it was started."""
        if self.since is None:
            return
        duration = round((time.monotonic() - self.since) * 1000)
        self.since = None
        data = {"resumed": self.resumed, "reason": reason, "duration_ms": duration}
        self.later("agentEnd", data)

    async def drain(self) -> None:
        await self._queue.join()

    def kill(self) -> None:
        """Stop the background runs, and what they started."""
        if self._worker:
            self._worker.cancel()

    def _runs(self, event: str, data: dict[str, Any]) -> list[_Run]:
        current = self.current
        if not current:
            return []
        matching = [h for h in current.hooks if h.event == event]
        if not matching:
            return []
        payload = self._payload(event, data, current)
        return [_Run(hook, current, payload, self.turn) for hook in matching]

    def _payload(self, event: str, data: dict[str, Any], current: HookSet) -> bytes:
        made = EVENTS[event](
            chat_id=self.chat_id,
            agent_id=current.agent,
            turn_id=None if event in TURNLESS else f"{self.instance}-{self.turn}",
            event=event,
            instance=self.instance,  # a key of Protean's own: instances of one agent
            **data,
        )
        out = made.model_dump(by_alias=True, mode="json")
        if out.get("turnId") is None:
            del out["turnId"]
        return json.dumps(out, ensure_ascii=False).encode(errors="replace")

    def _later(self, run: _Run) -> None:
        self.pending += 1
        self._queue.put_nowait(run)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._work())

    async def _work(self) -> None:
        while not self._queue.empty():
            run = self._queue.get_nowait()
            try:
                await self._safely(run)
            finally:
                self.pending -= 1
                self._queue.task_done()
        self.settled()

    async def _safely(self, run: _Run) -> None:
        try:
            await self._run(run)
        except Exception:  # a hook never stops its agent, nor the hooks behind it
            log.exception("The hook %s could not be run", run.hook.id)

    async def _run(self, run: _Run) -> None:
        hook = run.hook
        key = uuid.uuid4().hex[:12]
        self.record(
            run.turn,
            HookStartData(
                run=key, event=hook.event, hook=hook.id, wait=bool(hook.wait)
            ),
        )
        began = time.monotonic()
        code, said = None, ""
        try:
            code, said = await _execute(run)
        finally:
            end = HookEndData(
                run=key,
                event=hook.event,
                hook=hook.id,
                exit_code=code,
                duration_ms=round((time.monotonic() - began) * 1000),
                stderr=said,
            )
            self.record(run.turn, end)


async def _execute(run: _Run) -> tuple[int | None, str]:
    """Run one hook's command: its exit code (None when the time limit stopped it) and the end of
    what it wrote to stderr."""
    hook, current = run.hook, run.of
    folder = current.folder
    if hook.cwd:
        folder = folder / "hooks" / current.agent / hook.cwd
    given = current.values.get(hook.id, {})
    env = child_env({n: given[n] for n in hook.env or [] if n in given})
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as errors:
        stdin.write(run.payload)
        stdin.seek(0)
        try:
            proc = await processes.start(
                [shell.SHELL, "-c", hook.action],
                cwd=folder,
                env=env,
                stdin=stdin,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=errors,
            )
        except OSError as exc:
            return 127, f"It could not be started: {exc.strerror or exc}."
        try:
            await asyncio.wait_for(proc.wait(), config.HOOK_TIMEOUT)
        except TimeoutError:
            await processes.stop(proc)
            log.warning(
                "The hook %s was stopped after %s s", hook.id, config.HOOK_TIMEOUT
            )
            return None, _tail(errors, given)
        except asyncio.CancelledError:
            await processes.stop(proc)
            raise
        processes.forget(proc)
        if proc.returncode:
            log.warning("The hook %s exited with code %s", hook.id, proc.returncode)
        return proc.returncode, _tail(errors, given)


def _tail(errors: Any, secrets: dict[str, str]) -> str:
    errors.seek(0, 2)
    errors.seek(max(0, errors.tell() - config.HOOK_ERROR_BYTES))
    text = errors.read().decode(errors="replace").strip()
    for value in sorted(secrets.values(), key=len, reverse=True):
        if len(value) >= 4:
            text = text.replace(value, "***")
    return text


# ---- one for each agent instance, kept while Protean runs ---------------------------------------------------

_agents: dict[tuple[str, str], AgentHooks] = {}


def of(
    chat_id: str,
    instance: str,
    record: Callable[[int, EntryData], None],
    settled: Callable[[], None],
) -> AgentHooks:
    """The instance's hooks: whether it is started is remembered after its chat is closed."""
    found = _agents.get((chat_id, instance))
    if found is None:
        found = _agents[(chat_id, instance)] = AgentHooks(
            chat_id, instance, record, settled
        )
    return found


def running(chat_id: str) -> bool:
    return any(h.pending for (chat, _), h in _agents.items() if chat == chat_id)


def end_chat(chat_id: str, reason: str) -> None:
    for (chat, _), hooks in _agents.items():
        if chat == chat_id:
            hooks.end(reason)


async def shutdown(seconds: float) -> None:
    """Protean closes: every started instance ends, and the hooks get `seconds` to finish."""
    for hooks in _agents.values():
        hooks.end("appClosed")
    waiting = [asyncio.create_task(h.drain()) for h in _agents.values() if h.pending]
    if waiting:
        _, late = await asyncio.wait(waiting, timeout=seconds)
        for task in late:
            task.cancel()
    for hooks in _agents.values():
        hooks.kill()
    workers = [h._worker for h in _agents.values() if h._worker]
    if workers:
        await asyncio.wait(workers)
    _agents.clear()
