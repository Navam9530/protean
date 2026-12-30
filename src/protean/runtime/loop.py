"""An agent's loop. A turn starts when a message wakes it, and ends when a reply calls no tool, or
when it is stopped or fails. A message that arrives meanwhile is read at the next step: after the
reply and all its tool results. Each entry is written as soon as it is whole.

The family's hooks hear what happens here (see hooks.py), and its MCP servers are used here: their
tools are listed for an agent's first turn, and one that cannot be used is said to the agent.
"""

import asyncio
import functools
import logging
import time
import uuid
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Any

from protean import config
from protean.chat import database, index, store
from protean.chat.schemas import (
    AssistantData,
    EntryData,
    ErrorInfo,
    MediaBlock,
    ModelRef,
    TextBlock,
    ThinkingBlock,
    Timing,
    ToolCallBlock,
    ToolDef,
    ToolResultData,
    UserData,
)
from protean.core.errors import AppError
from protean.providers.adapter import (
    Block,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolDelta,
    ToolStart,
    adapter_for,
)
from protean.providers.generate import Try, generate
from protean.providers.history import build_request
from protean.runtime import agent_setup, bash, context, hooks, live
from protean.runtime.environment import child_env
from protean.runtime.mcp import servers
from protean.runtime.mcp import tools as mcp_tools
from protean.runtime.mcp.failure import Failure
from protean.runtime.results import Outcome

log = logging.getLogger(__name__)

NOT_RUN = "Not run: your reply was cut off at the output limit. Make the call again."
REASONS = {  # a reply's stop -> the reason its turn ended, as hooks are told it
    "end_turn": "naturalEnd",
    "tool_use": "naturalEnd",
    "max_tokens": "maxTokens",
    "refusal": "providerStop",
    "interrupted": "interrupted",
    "error": "failed",
}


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


async def stop(
    chat: live.LiveChat, note: str = context.STOPPED, reason: str = "stopped"
) -> list[live.Queued]:
    """Stop everything the chat is doing; returns the messages that were still waiting. What is
    whole stays, and each agent that was running is told (`note`). Its agents end (`agentEnd`
    hears `reason`) and its MCP servers close."""
    returned: list[live.Queued] = []
    stopping = []
    for agent in list(chat.agents.values()):
        returned += agent.queue
        agent.queue = []
        _show_queue(agent)
        if agent.task and not agent.task.done():
            if (
                not agent.task.cancelling()
            ):  # once: twice would cut its cleaning up short
                agent.note = note
                agent.task.cancel()
            stopping.append(agent.task)
    if stopping:
        await asyncio.wait(stopping)
    hooks.end_chat(chat.id, reason)
    await servers.release(chat.id)
    return returned


async def shutdown() -> None:
    """Protean closes: agents stop, their hooks get a moment, servers and chats close."""
    for chat in live.loaded():
        await stop(chat, context.CLOSED, "appClosed")
    await hooks.shutdown(config.SHUTDOWN_SECONDS)
    await servers.close_all()
    live.close_all()


def ongoing(chat: live.LiveChat, agent: live.LiveAgent) -> bool:
    """Whether more is going to happen for the agent without anything being sent."""
    return agent.task is not None or _hooks(chat, agent).pending > 0


# ---- running an agent -------------------------------------------------------------------------------------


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
        return
    agent.set_state("idle")
    if not _hooks(chat, agent).pending:  # else the last hook says it is done
        agent.publish("done")
    live.rest(chat)


def _hooks(chat: live.LiveChat, agent: live.LiveAgent) -> hooks.AgentHooks:
    return hooks.of(
        chat.id,
        agent.name,
        functools.partial(_record_hook, chat.id, agent.name),
        functools.partial(_hooks_done, chat.id, agent.name),
    )


def _record_hook(chat_id: str, instance: str, turn: int, data: EntryData) -> None:
    chat = live.load(chat_id)  # a hook may outlast its chat's being open
    chat.record(chat.agent(instance), turn, data)


def _hooks_done(chat_id: str, instance: str) -> None:
    chat = live.get(chat_id)
    agent = chat.agents.get(instance) if chat else None
    if chat and agent and agent.task is None:
        agent.publish("done")
        live.rest(chat)


# ---- a turn -----------------------------------------------------------------------------------------------


@dataclass
class _Turn:
    chat: live.LiveChat
    agent: live.LiveAgent
    number: int
    setup: agent_setup.Setup
    hooks: hooks.AgentHooks

    def record(self, data: EntryData) -> None:
        self.chat.record(self.agent, self.number, data)


async def _turn(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    number = store.last_turn(chat.db, agent.name) + 1
    agent.set_state("active")
    try:
        setup = agent_setup.load(chat.family, agent.template)
    except (AppError, OSError, ValueError) as exc:  # the turn ends saying why
        _deliver(chat, agent, number)
        chat.record(agent, number, _cannot_run(exc))
        _ended(chat, agent)
        return
    turn = _Turn(chat, agent, number, setup, _hooks(chat, agent))
    turn.hooks.use(setup.hooks, number)
    began = time.monotonic()
    said: str | None = None  # the turn's input, while the turn is going
    try:
        await turn.hooks.begin(ran_before=context.has_run(chat.db, agent.name))
        await _prepare(turn)
        said = _deliver(chat, agent, number)
        await turn.hooks.fire(
            "turnStart", {"model": _model(turn), "input": {"text": said}}
        )
        reply = await _steps(turn)
        error = reply.error.message if reply.error else None
        ended = _turn_end(turn, said, began, REASONS[reply.stop], error)
        said = None
        await turn.hooks.fire("turnEnd", ended)
    except asyncio.CancelledError:
        if said is not None:
            turn.record(context.note("interrupted", agent.note))
            turn.hooks.later(
                "turnEnd", _turn_end(turn, said, began, "interrupted", None)
            )
        raise
    finally:
        _ended(chat, agent)


async def _prepare(turn: _Turn) -> None:
    """What the history needs before this turn's messages."""
    chat, agent = turn.chat, turn.agent
    served: list[ToolDef] = []
    if not context.has_run(chat.db, agent.name):
        served = await _served(turn)
    else:
        for spec in turn.setup.servers:
            running = servers.existing(spec, chat.id, agent.name)
            if running and running.ended:
                _down(agent, spec.entry.id, "it stopped.")
    for data in context.before_turn(chat.db, agent.name, turn.setup, served):
        turn.record(data)
    _write_notices(turn)


async def _served(turn: _Turn) -> list[ToolDef]:
    """The tools of the agent's servers, each started for it; one that cannot be is left out."""
    if not turn.setup.servers:
        return []
    turn.agent.set_state("waiting")

    async def listed(spec: servers.Spec) -> list[ToolDef]:
        server = servers.server(spec, turn.chat.id, turn.agent.name)
        try:
            return mcp_tools.definitions(spec.entry, await server.tools())
        except Failure as failed:
            _down(turn.agent, spec.entry.id, failed.message)
        except Exception as exc:  # one server's surprise must not end the turn
            log.exception(
                "The tools of the MCP server %s could not be listed", spec.entry.id
            )
            _down(
                turn.agent, spec.entry.id, server.hide(f"{type(exc).__name__}: {exc}")
            )
        return []

    found = await asyncio.gather(*(listed(s) for s in turn.setup.servers))
    turn.agent.set_state("active")
    return [tool for tools in found for tool in tools]


async def _steps(turn: _Turn) -> AssistantData:
    """Replies and their tool calls, until a reply calls none; that one is returned."""
    while True:
        reply = await _reply(turn)
        calls = [b for b in reply.content if isinstance(b, ToolCallBlock)]
        if not calls or reply.stop not in ("tool_use", "max_tokens"):
            return reply
        if reply.stop == "tool_use":
            await _run_calls(turn, calls)
        else:
            for call in calls:
                _record_result(turn, call, Outcome(NOT_RUN, "error"), 0)
        _write_notices(turn)
        _deliver(turn.chat, turn.agent, turn.number)


def _deliver(chat: live.LiveChat, agent: live.LiveAgent, turn: int) -> str:
    """Write the waiting messages; returns their text."""
    if not agent.queue:
        return ""
    waiting, agent.queue = agent.queue, []
    for message in waiting:
        chat.record(agent, turn, UserData(content=[TextBlock(text=message.text)]))
    _show_queue(agent)
    return "\n\n".join(m.text for m in waiting)


def _show_queue(agent: live.LiveAgent) -> None:
    agent.publish("queued", list(agent.queue))


def _down(agent: live.LiveAgent, server_id: str, why: str) -> None:
    """Tell the agent once that a server's tools fail for now."""
    if server_id not in agent.down:
        agent.down.add(server_id)
        text = f"The MCP server “{server_id}” is not available: {why} Its tools fail until it is back."
        agent.notices.append(context.note("mcp_down", text))


def _up(agent: live.LiveAgent, server_id: str) -> None:
    if server_id in agent.down:
        agent.down.discard(server_id)
        agent.notices.append(
            context.note("mcp_up", f"The MCP server “{server_id}” is back.")
        )


def _write_notices(turn: _Turn) -> None:
    notices, turn.agent.notices = turn.agent.notices, []
    for notice in notices:
        turn.record(notice)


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


def _model(turn: _Turn) -> dict[str, str]:
    return {"provider": turn.setup.target.provider, "name": turn.setup.target.model}


def _turn_end(
    turn: _Turn, said: str, began: float, reason: str, error: str | None
) -> dict[str, Any]:
    entries = store.turn(turn.chat.db, turn.agent.name, turn.number, "assistant")
    replies = [e.data for e in entries if e.data]
    used = [r.usage for r in replies]
    costs = [r.cost.usd if r.cost else None for r in replies]
    cost = None
    if costs and None not in costs:
        cost = round(sum(c for c in costs if c is not None), 8)
    return {
        "model": _model(turn),
        "input": {"text": said},
        "reason": reason,
        "error": error,
        "usage": {
            "input_tokens": sum(u.input + u.cache_read + u.cache_write for u in used),
            "output_tokens": sum(u.output for u in used),
            "cached_tokens": sum(u.cache_read for u in used),
            "cost": cost,
        },
        "duration_ms": round((time.monotonic() - began) * 1000),
    }


# ---- the model's reply -------------------------------------------------------------------------------------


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


class _Texts:
    """textStart and textEnd for a reply's text and thinking. The hooks that wait are held until
    the reply is over, as a model's stream cannot be paused."""

    def __init__(self, turn: _Turn) -> None:
        self.hooks = turn.hooks
        self.listening = turn.hooks.listens("textStart", "textEnd")
        self.open: dict[
            int, tuple[bool, float, list[str]]
        ] = {}  # thinking, began, pieces
        self.held: list = []

    async def delta(self, index: int, text: str, thinking: bool) -> None:
        if not self.listening:
            return
        if index not in self.open:
            self.open[index] = (thinking, time.monotonic(), [])
            await self.hooks.fire("textStart", {"thinking": thinking}, self.held)
        self.open[index][2].append(text)

    async def block(self, index: int, block: Any) -> None:
        if (
            not self.listening
            or not isinstance(block, TextBlock | ThinkingBlock)
            or not block.text
        ):
            return
        await self.delta(index, "", isinstance(block, ThinkingBlock))
        await self.hooks.fire("textEnd", self._end(index, block.text, True), self.held)

    async def cut(self) -> None:
        """End what the reply did not finish."""
        for i in list(self.open):
            await self.hooks.fire("textEnd", self._end(i, None, False), self.held)

    def _end(self, index: int, text: str | None, completed: bool) -> dict[str, Any]:
        thinking, began, pieces = self.open.pop(index)
        return {
            "thinking": thinking,
            "text": "".join(pieces) if text is None else text,
            "completed": completed,
            "duration_ms": round((time.monotonic() - began) * 1000),
        }


async def _reply(turn: _Turn) -> AssistantData:
    """One step: the model's reply, each try recorded, streamed to whoever watches."""
    chat, agent, setup = turn.chat, turn.agent, turn.setup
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
    texts = _Texts(turn)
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
                    turn.record(item)
                    done = item
                    await texts.cut()
                case TextDelta(index=i, text=text):
                    pieces.add(("text", i), text)
                    await texts.delta(i, text, False)
                case ThinkingDelta(index=i, text=text):
                    pieces.add(("thinking", i), text)
                    await texts.delta(i, text, True)
                case Block(index=i, block=block):
                    await texts.block(i, block)
                case ToolStart(index=i, call_id=call_id, name=name):
                    pieces.flush()
                    started = {"index": i, "callId": call_id, "name": name, "text": ""}
                    agent.publish("tool_args", started)
                case ToolDelta(index=i, text=text):
                    pieces.add(("args", i), text)
    except asyncio.CancelledError:
        pieces.flush()
        if trying:  # keep what there is of the reply
            turn.record(trying.data(stop="interrupted"))
        await texts.cut()
        turn.hooks.queue_held(texts.held)
        raise
    except Exception:  # a fault of Protean's own: the turn ends saying so, not silently
        pieces.flush()
        log.exception("No reply for the agent %s of chat %s", agent.name, chat.id)
        error = ProviderError("internal", "Protean could not get a reply: see its log.")
        done = (trying or Try(setup.target, 1)).data(error=error)
        turn.record(done)
    finally:
        agent.reply = None
    assert done is not None
    await turn.hooks.run_held(texts.held)
    return done


# ---- tools -------------------------------------------------------------------------------------------------


async def _run_calls(turn: _Turn, calls: list[ToolCallBlock]) -> None:
    """All of a reply's calls at once. One that fails stops none of the others."""
    offered = {
        t.name: t
        for t in store.prompt_in_use(turn.chat.db, turn.agent.name).tools or []
    }
    turn.agent.set_state("waiting")
    await asyncio.gather(
        *(_run_call(turn, call, offered.get(call.name)) for call in calls)
    )


def _refusal(
    call: ToolCallBlock, tool: ToolDef | None, setup: agent_setup.Setup
) -> str | None:
    """Why a call is not run. What the agent may do now counts, not only what it was told."""
    if tool is None:
        return f"There is no tool named “{call.name}”."
    if tool.source == "mcp":
        spec = setup.server(tool.server or "")
        if spec is None or tool.original in (spec.entry.disabled_tools or []):
            return "This tool is turned off for this agent."
    elif not setup.bash:
        return "Bash is turned off for this agent."
    if call.invalid_args is not None:
        return f"The arguments were not a JSON object: {call.invalid_args[:500]}"
    if tool.source == "builtin":
        command = call.args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "bash needs `command`: a non-empty string."
    return None


def _hook_tool(tool: ToolDef, setup: agent_setup.Setup) -> dict[str, Any]:
    """A tool as a hook is told of it: an MCP one by the name the family gives it, and its server."""
    if tool.source != "mcp":
        return {"source": "harness", "name": tool.name}
    spec = setup.server(tool.server or "")
    aliases = (spec.entry.tool_aliases if spec else None) or {}
    name = aliases.get(tool.original or "", tool.original or tool.name)
    return {"source": "mcp", "name": name, "mcp_id": tool.server}


async def _run_call(turn: _Turn, call: ToolCallBlock, tool: ToolDef | None) -> None:
    agent = turn.agent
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
    outcome = Outcome("The call was stopped before it ran.", "interrupted")
    used: dict[str, Any] | None = None  # what preToolUse was told, once it was
    media: list[tuple[str, str, int]] = []
    try:
        if refused := _refusal(call, tool, turn.setup):
            outcome = Outcome(refused, "error")
        else:
            assert tool
            used = {
                "id": call.call_id,
                "tool": _hook_tool(tool, turn.setup),
                "input": call.args,
            }
            await turn.hooks.fire("preToolUse", used)
            if tool.source == "mcp":
                outcome = await _call_server(turn, tool, call.args)
            else:
                running.command = bash.Command(
                    call.args["command"],
                    env=child_env(turn.setup.env),
                    timeout=turn.setup.bash_timeout,
                    takes=turn.setup.target.takes,
                    on_output=lambda text: pieces.add("output", text),
                )
                outcome = await running.command.run()
    except asyncio.CancelledError:
        if running.command:
            outcome = running.command.stopped()
        elif used:
            outcome = Outcome("The call was stopped before it finished.", "interrupted")
        if used:
            turn.hooks.later("postToolUse", _used(turn, used, outcome, [], began))
        raise
    except Exception:
        log.exception("A call of chat %s could not be run", turn.chat.id)
        outcome = Outcome("Protean could not run the call: see its log.", "error")
    finally:
        pieces.flush()
        agent.tools.pop(call.call_id, None)
        media = _record_result(turn, call, outcome, time.monotonic() - began)
    for digest, kind, count in media:  # what the model is now sent besides text
        data = {"id": digest, "mime_type": kind, "direction": "input"}
        await turn.hooks.fire("mediaStart", data)
        path = str(turn.chat.folder / "blobs" / digest)
        ended = {
            **data,
            "path": path,
            "size_bytes": count,
            "completed": True,
            "duration_ms": 0,
        }
        await turn.hooks.fire("mediaEnd", ended)
    if used:
        await turn.hooks.fire("postToolUse", _used(turn, used, outcome, media, began))


def _used(
    turn: _Turn,
    used: dict[str, Any],
    outcome: Outcome,
    media: list[tuple[str, str, int]],
    began: float,
) -> dict[str, Any]:
    """What postToolUse is told: preToolUse's keys, and how it went."""
    ok = outcome.status == "ok"
    files = [
        {"mime_type": kind, "path": str(turn.chat.folder / "blobs" / digest)}
        for digest, kind, _ in media
    ]
    return {
        **used,
        "success": ok,
        "output": {"text": outcome.text, "media": files},
        "error": None if ok else outcome.text[-500:],
        "duration_ms": round((time.monotonic() - began) * 1000),
    }


async def _call_server(turn: _Turn, tool: ToolDef, args: dict[str, Any]) -> Outcome:
    server_id = tool.server or ""
    spec = turn.setup.server(server_id)
    assert spec  # refused otherwise
    server = servers.server(spec, turn.chat.id, turn.agent.name)
    timeout = turn.setup.mcp_timeouts.get(server_id, config.DEFAULT_MCP_TIMEOUT)
    try:
        await server.client()
        _up(turn.agent, server_id)
        result = await server.call(tool.original or tool.name, args, timeout)
    except Failure as failed:
        _down(turn.agent, server_id, failed.message)
        said = f"The MCP server “{server_id}” could not be started: {failed.message}"
        return Outcome(said, "error")
    except servers.ServerGone:
        _down(turn.agent, server_id, "it stopped.")
        return Outcome(
            f"The MCP server “{server_id}” stopped while running this call.", "error"
        )
    except Exception as exc:  # noqa: BLE001 - an MCPError, or what the SDK makes of a bad answer
        message = getattr(exc, "message", None)
        if message and "timed out" in str(message):
            return Outcome(f"The call timed out after {timeout} s.", "error")
        said = (
            f"The server answered with an error: {message}" if message else f"{exc!r}"
        )
        return Outcome(server.hide(said), "error")
    return mcp_tools.outcome(result, turn.setup.target.takes)


def _record_result(
    turn: _Turn, call: ToolCallBlock, outcome: Outcome, seconds: float
) -> list[tuple[str, str, int]]:
    """Write a call's result; returns its files (blob, type, bytes)."""
    content: list[TextBlock | MediaBlock] = [TextBlock(text=outcome.text)]
    media = []
    for kind, data in outcome.media:
        digest = store.add_blob(turn.chat.folder, data)
        content.append(MediaBlock.model_validate({"blob": digest, "mime_type": kind}))
        media.append((digest, kind, len(data)))
    duration = round(seconds * 1000)
    detail: dict[str, Any] = {}
    if outcome.exit_code is not None:
        detail["exitCode"] = outcome.exit_code
    result = ToolResultData(
        call_id=call.call_id,
        name=call.name,
        status=outcome.status,
        content=content,
        duration_ms=duration,
        detail=detail,
    )
    turn.record(result)
    ended = {"callId": call.call_id, "status": outcome.status, "durationMs": duration}
    turn.agent.publish("tool_end", ended)
    return media
