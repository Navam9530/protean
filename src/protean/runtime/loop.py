"""An agent's loop. A turn starts when a message wakes it, and ends when a reply calls no tool, or
when it is stopped or fails. A message that arrives meanwhile is read at the next step: after the
reply and all its tool results. Each entry is written as soon as it is whole."""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Hashable
from typing import Any

from protean import config
from protean.chat import database, index, store
from protean.chat.schemas import (
    AssistantData,
    ErrorInfo,
    MediaBlock,
    ModelRef,
    TextBlock,
    Timing,
    ToolCallBlock,
    ToolResultData,
    UserData,
)
from protean.core.errors import AppError
from protean.providers.adapter import (
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolDelta,
    ToolStart,
    adapter_for,
)
from protean.providers.generate import Try, generate
from protean.providers.history import build_request
from protean.runtime import agent_setup, bash, context, live
from protean.runtime.environment import child_env

log = logging.getLogger(__name__)

NOT_RUN = "Not run: your reply was cut off at the output limit. Make the call again."


def send(chat: live.LiveChat, text: str) -> live.Queued:
    """A message of the person's to the root, delivered at once if it is idle."""
    agent = chat.agent(live.ROOT)
    message = live.Queued(uuid.uuid4().hex, text)
    agent.queue.append(message)
    _show_queue(agent)
    if agent.task is None:
        _start(chat, agent)
    return message


def unsend(chat: live.LiveChat, message_id: str) -> bool:
    """Take back a message that is still waiting."""
    for agent in chat.agents.values():
        for message in agent.queue:
            if message.id == message_id:
                agent.queue.remove(message)
                _show_queue(agent)
                return True
    return False


async def stop(chat: live.LiveChat, note: str = context.STOPPED) -> list[live.Queued]:
    """Stop everything the chat is doing; returns the messages that were still waiting. What is
    whole stays, and each agent that was running is told (`note`)."""
    returned: list[live.Queued] = []
    stopping = []
    for agent in list(chat.agents.values()):
        returned += agent.queue
        agent.queue = []
        _show_queue(agent)
        if agent.task and not agent.task.done():
            if (
                not agent.task.cancelling()
            ):  # once: a second would cut its cleaning up short
                agent.note = note
                agent.task.cancel()
            stopping.append(agent.task)
    if stopping:
        await asyncio.wait(stopping)
    return returned


async def shutdown() -> None:
    for chat in live.loaded():
        await stop(chat, context.CLOSED)
    live.close_all()


def _start(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    agent.set_state("active")
    agent.task = asyncio.create_task(_run(chat, agent))
    # not a `finally` in the task: one cancelled before its first step never runs any of it
    agent.task.add_done_callback(lambda task: _finished(chat, agent, task))


async def _run(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    while agent.queue:
        await _turn(chat, agent)


def _finished(chat: live.LiveChat, agent: live.LiveAgent, task: asyncio.Task) -> None:
    error = None if task.cancelled() else task.exception()
    if error:
        log.error(
            "The agent %s of chat %s stopped on an error",
            agent.name,
            chat.id,
            exc_info=error,
        )
    agent.task = None
    agent.reply = None
    agent.tools.clear()
    if (
        agent.queue and not error
    ):  # sent while it was ending or stopping: the next message
        _start(chat, agent)
    else:
        agent.set_state("idle")
        agent.publish("done")
        live.rest(chat)


async def _turn(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    turn = store.last_turn(chat.db, agent.name) + 1
    agent.set_state("active")
    try:
        try:
            setup = agent_setup.load(chat.family, agent.template)
        except (AppError, OSError, ValueError) as exc:  # the turn ends saying why
            _deliver(chat, agent, turn)
            chat.record(agent, turn, _cannot_run(exc))
            return
        for data in context.before_turn(chat.db, agent.name, setup):
            chat.record(agent, turn, data)
        _deliver(chat, agent, turn)
        while True:
            reply = await _reply(chat, agent, setup, turn)
            calls = [b for b in reply.content if isinstance(b, ToolCallBlock)]
            if not calls or reply.stop not in ("tool_use", "max_tokens"):
                break
            if reply.stop == "tool_use":
                await _run_calls(chat, agent, setup, turn, calls)
            else:
                for call in calls:
                    _record_result(
                        chat, agent, turn, call, bash.Outcome(NOT_RUN, "error"), 0
                    )
            _deliver(chat, agent, turn)
    except asyncio.CancelledError:
        chat.record(agent, turn, context.interrupted(agent.note))
        raise
    finally:
        _ended(chat, agent)


def _deliver(chat: live.LiveChat, agent: live.LiveAgent, turn: int) -> None:
    if not agent.queue:
        return
    waiting, agent.queue = agent.queue, []
    for message in waiting:
        chat.record(agent, turn, UserData(content=[TextBlock(text=message.text)]))
    _show_queue(agent)


def _show_queue(agent: live.LiveAgent) -> None:
    agent.publish("queued", list(agent.queue))


def _ended(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    if agent.name == live.ROOT:
        database.backup(chat.db, chat.folder / "chat.db")
        index.update(live.index_db(), chat.id, updated=store.now_ms())


def _cannot_run(error: Exception) -> AssistantData:
    """A turn that could not ask any model: why, in the place of its reply."""
    if isinstance(error, AppError):
        message = error.message
    else:
        log.error("An agent could not be set up", exc_info=error)
        message = "Protean could not set this agent up: see its log."
    return AssistantData(
        stop="error",
        error=ErrorInfo(code="settings", message=message),
        model=ModelRef(connection="", provider="", api="", name=""),
        timing=Timing(started=store.now_ms()),
    )


# ---- the model's reply -----------------------------------------------------------------------------------


class _Batch:
    """Small pieces go out together, at most every `seconds`."""

    def __init__(self, seconds: float, send: Callable[[Any, str], None]) -> None:
        self.seconds = seconds
        self.send = send
        self.pieces: dict[Hashable, str] = {}
        self.timer: asyncio.TimerHandle | None = None

    def add(self, key: Hashable, text: str) -> None:
        self.pieces[key] = self.pieces.get(key, "") + text
        if self.timer is None:
            self.timer = asyncio.get_running_loop().call_later(self.seconds, self.flush)

    def flush(self) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None
        pieces, self.pieces = self.pieces, {}
        for key, text in pieces.items():
            self.send(key, text)


async def _reply(
    chat: live.LiveChat, agent: live.LiveAgent, setup: agent_setup.Setup, turn: int
) -> AssistantData:
    """One step: the model's reply, each try recorded, streamed to whoever watches."""
    prompt = store.prompt_in_use(chat.db, agent.name)

    def build(failed: list[AssistantData]):
        return build_request(
            store.context(chat.db, agent.name),
            setup.target,
            system=prompt.system or "",
            tools=prompt.tools or [],
            cache_key=f"{chat.id}:{agent.name}",
            blob=lambda digest: store.read_blob(chat.folder, digest),
            failed=failed,
        )

    def send(key: tuple[str, int], text: str) -> None:
        kind, index_ = key
        if kind == "args":
            agent.publish("tool_args", {"index": index_, "text": text})
        else:
            agent.publish("delta", {"index": index_, "kind": kind, "text": text})

    agent.set_state("active")
    pieces = _Batch(config.DELTA_SECONDS, send)
    trying: Try | None = None
    done: AssistantData | None = None
    try:
        async for item in generate(adapter_for(setup.target), build):
            match item:
                case Try():
                    trying = agent.reply = item
                    agent.publish("reply", {"attempt": item.attempt})
                case AssistantData():
                    pieces.flush()
                    trying = agent.reply = None
                    chat.record(agent, turn, item)
                    done = item
                case TextDelta(index=i, text=text):
                    pieces.add(("text", i), text)
                case ThinkingDelta(index=i, text=text):
                    pieces.add(("thinking", i), text)
                case ToolStart(index=i, call_id=call_id, name=name):
                    pieces.flush()
                    started = {"index": i, "callId": call_id, "name": name, "text": ""}
                    agent.publish("tool_args", started)
                case ToolDelta(index=i, text=text):
                    pieces.add(("args", i), text)
    except asyncio.CancelledError:
        pieces.flush()
        if trying:  # keep what there is of the reply
            chat.record(agent, turn, trying.data(stop="interrupted"))
        raise
    except Exception:  # a fault of Protean's own: the turn ends saying so, not silently
        pieces.flush()
        log.exception("No reply for the agent %s of chat %s", agent.name, chat.id)
        error = ProviderError("internal", "Protean could not get a reply: see its log.")
        done = (trying or Try(setup.target, 1)).data(error=error)
        chat.record(agent, turn, done)
    finally:
        agent.reply = None
    assert done is not None
    return done


# ---- tools -----------------------------------------------------------------------------------------------


async def _run_calls(
    chat: live.LiveChat,
    agent: live.LiveAgent,
    setup: agent_setup.Setup,
    turn: int,
    calls: list[ToolCallBlock],
) -> None:
    """All of a reply's calls at once. One that fails stops none of the others."""
    offered = {t.name for t in store.prompt_in_use(chat.db, agent.name).tools or []}
    agent.set_state("waiting")
    await asyncio.gather(
        *(_run_call(chat, agent, setup, turn, call, offered) for call in calls)
    )


def _refusal(
    call: ToolCallBlock, setup: agent_setup.Setup, offered: set[str]
) -> str | None:
    """Why a call is not run. What the agent may do now counts, not only what it was told."""
    if call.name != "bash" or call.name not in offered:
        return f"There is no tool named “{call.name}”."
    if not setup.bash:
        return "Bash is turned off for this agent."
    if call.invalid_args is not None:
        return f"The arguments were not a JSON object: {call.invalid_args[:500]}"
    command = call.args.get("command")
    if not isinstance(command, str) or not command.strip():
        return "bash needs `command`: a non-empty string."
    return None


async def _run_call(
    chat: live.LiveChat,
    agent: live.LiveAgent,
    setup: agent_setup.Setup,
    turn: int,
    call: ToolCallBlock,
    offered: set[str],
) -> None:
    began = time.monotonic()
    running = agent.tools[call.call_id] = live.Running(
        call.call_id, call.name, call.args
    )
    shown = {"callId": call.call_id, "name": call.name, "args": call.args}
    agent.publish("tool_start", shown)

    def send(_: Hashable, text: str) -> None:
        assert running.command
        lines = running.command.output.lines
        text = text[-config.LIVE_OUTPUT_CHARS :]
        agent.publish(
            "tool_output", {"callId": call.call_id, "text": text, "lines": lines}
        )

    pieces = _Batch(config.TOOL_OUTPUT_SECONDS, send)
    outcome = bash.Outcome("The command was stopped before it ran.", "interrupted")
    try:
        if refused := _refusal(call, setup, offered):
            outcome = bash.Outcome(refused, "error")
        else:
            running.command = bash.Command(
                call.args["command"],
                env=child_env(setup.env),
                timeout=setup.bash_timeout,
                takes=setup.target.takes,
                on_output=lambda text: pieces.add("output", text),
            )
            outcome = await running.command.run()
    except asyncio.CancelledError:
        if running.command:
            outcome = running.command.stopped()
        raise
    except Exception:
        log.exception("A command of chat %s could not be run", chat.id)
        outcome = bash.Outcome(
            "Protean could not run the command: see its log.", "error"
        )
    finally:
        pieces.flush()
        agent.tools.pop(call.call_id, None)
        _record_result(chat, agent, turn, call, outcome, time.monotonic() - began)


def _record_result(
    chat: live.LiveChat,
    agent: live.LiveAgent,
    turn: int,
    call: ToolCallBlock,
    outcome: bash.Outcome,
    seconds: float,
) -> None:
    content: list[TextBlock | MediaBlock] = [TextBlock(text=outcome.text)]
    if outcome.media:
        kind, data = outcome.media
        content.append(
            MediaBlock.model_validate(
                {"blob": store.add_blob(chat.folder, data), "mime_type": kind}
            )
        )
    duration = round(seconds * 1000)
    detail = {} if outcome.exit_code is None else {"exitCode": outcome.exit_code}
    result = ToolResultData(
        call_id=call.call_id,
        name=call.name,
        status=outcome.status,
        content=content,
        duration_ms=duration,
        detail=detail,
    )
    chat.record(agent, turn, result)
    agent.publish(
        "tool_end",
        {"callId": call.call_id, "status": outcome.status, "durationMs": duration},
    )
