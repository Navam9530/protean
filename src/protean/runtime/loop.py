"""An agent's loop. A turn starts when a message, or a note that something it started has finished,
wakes it, and ends when a reply calls no tool, or when it is stopped or fails. What arrives
meanwhile is read at the next step: after the reply and all its tool results. Each entry is written
as soon as it is whole.

A sub-agent runs the same loop in a task of its own. Its last reply goes to its parent: as the
result of the call that waits for it, otherwise as a note that wakes the parent.

Older history is compacted (see compaction.py) before a request that would reach the threshold,
when asked, or when one was too large for the model; the latest prompt and tools are taken then.

The family's hooks hear what happens here (see hooks.py), and its MCP servers are used here: their
tools are listed for an agent's first turn, and one that cannot be used is said to the agent.
"""

import asyncio
import functools
import logging
import time
import uuid
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field, replace
from typing import Any

from protean import config
from protean.chat import database, index, store
from protean.chat.schemas import (
    AssistantData,
    CompactEndData,
    CompactReason,
    CompactStartData,
    EntryData,
    ErrorInfo,
    HarnessData,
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
from protean.core.errors import CONFLICT, AppError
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
from protean.runtime import (
    agent_setup,
    bash,
    builtin_tools,
    compaction,
    context,
    hooks,
    jobs,
    live,
    subagents,
)
from protean.runtime.environment import child_env
from protean.runtime.mcp import servers
from protean.runtime.mcp import tools as mcp_tools
from protean.runtime.mcp.failure import Failure
from protean.runtime.results import Outcome

log = logging.getLogger(__name__)

NOT_RUN = "Not run: your reply was cut off at the output limit. Make the call again."
NO_REPLY = Outcome("It was stopped before it replied.", "interrupted")
TRY_BACKGROUND = "For a command that needs longer, run it with `background`."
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
    message = live.Queued(uuid.uuid4().hex, text)
    _give(chat, chat.agent(live.ROOT), message)
    return message


def unsend(chat: live.LiveChat, message_id: str) -> bool:
    """Take back a message of the person's that is still waiting."""
    if not (root := chat.agents.get(live.ROOT)):
        return False
    for message in root.queue:
        if message.id == message_id and message.note is None:
            root.queue.remove(message)
            _show_queue(root)
            return True
    return False


def ask_compaction(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    """ "Compact now" and "Apply latest": done at the agent's next step, or at the start of its
    next turn, where it is written at once so that it outlives Protean."""
    if agent.released:
        raise AppError(409, CONFLICT, "This agent was released: it does not run again.")
    if not context.has_run(chat.db, agent.name):
        raise AppError(409, CONFLICT, "There is nothing to compact yet.")
    if agent.task:
        agent.compact_asked = True
        _show_asked(chat, agent)
    else:
        _ask_later(chat, agent)


def asked(chat: live.LiveChat, agent: live.LiveAgent) -> bool:
    """Whether a compaction is asked for and not yet begun."""
    if agent.compact_asked:
        return True
    return agent.task is None and compaction.waiting(chat.db, agent.name)


def _ask_later(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    agent.compact_asked = False
    if not compaction.waiting(chat.db, agent.name):
        if compaction.unfinished(chat.db, agent.name):  # cut off by Protean closing
            _write(chat, agent, CompactEndData())
        _write(chat, agent, CompactStartData(reason="manual"))
    _show_asked(chat, agent)


def _show_asked(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    agent.publish("asked", asked(chat, agent))


async def changes(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    """Look whether the agent would be told something else than it was last sent ("Apply
    latest"), without starting any server, and say so when that changed."""
    found = False
    if not agent.released and context.has_run(chat.db, agent.name):
        try:
            async with asyncio.timeout(config.CHANGES_SECONDS):
                found = await _differs(chat, agent)
        except (AppError, OSError, ValueError, TimeoutError) as exc:
            log.debug("No changes looked for, for %s: %s", agent.name, exc)
            return
    if found != agent.changed:
        agent.changed = found
        agent.publish("apply", found)


async def _differs(chat: live.LiveChat, agent: live.LiveAgent) -> bool:
    setup = agent_setup.load(chat.family, agent.template)
    in_use = store.prompt_in_use(chat.db, agent.name)
    known = mcp_tools.listed(in_use)
    served: list[ToolDef] = []
    for spec in setup.servers:
        if spec.entry.id not in known:
            return True  # a new one, or one that could not start: applying starts it
        running = servers.existing(spec, chat.id, agent.name)
        tools = None
        if running and not running.ended:
            try:
                tools = mcp_tools.definitions(spec.entry, await running.tools())
            except Exception as exc:  # noqa: BLE001 - what it listed before is kept
                log.debug("The MCP server %s did not list: %s", spec.entry.id, exc)
        if tools is None:
            tools = mcp_tools.kept(spec.entry, in_use.tools or [])
        served += tools
    background = subagents.may_background(chat.db, agent.name)
    offered = context.tools(setup, served, background)
    return context.differs(in_use, setup.instructions, offered)


async def stop(
    chat: live.LiveChat, note: str = context.STOPPED, reason: str = "stopped"
) -> list[live.Queued]:
    """Stop everything the chat is doing; returns the person's messages that were still waiting.
    What is whole stays, each agent that was running is told (`note`), and each parent hears what
    of its own was stopped. Temporary instances are released. The agents end (`agentEnd` hears
    `reason`) and the MCP servers close."""
    why = (
        "was stopped with the chat."
        if reason == "stopped"
        else "was cut off when Protean closed."
    )
    returned: list[live.Queued] = []
    if root := chat.agents.get(live.ROOT):
        returned = [q for q in root.queue if q.note is None]
        root.queue = [q for q in root.queue if q.note is not None]
    await _halt(chat, list(chat.agents), note, why)
    hooks.end_chat(chat.id, reason)
    for row in store.agents(chat.db):
        if row.parent and not row.persistent and row.released is None:
            _mark_released(chat, row.name)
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


def _give(chat: live.LiveChat, agent: live.LiveAgent, item: live.Queued) -> None:
    """Hand an agent a message, or a note of something it started: it wakes for it if it is idle.
    While it is being stopped a note is held, and written once it has stopped."""
    if item.note and chat.halting[agent.name]:
        agent.held.append(item.note)
        return
    agent.queue.append(item)
    _show_queue(agent)
    if agent.task is None:
        _start(chat, agent)


def _noted(note: HarnessData) -> live.Queued:
    text = "\n".join(block.text for block in note.content)
    return live.Queued(uuid.uuid4().hex, text, note=note)


def _write(chat: live.LiveChat, agent: live.LiveAgent, data: EntryData) -> None:
    """Add to an agent's history outside a turn."""
    chat.record(agent, store.last_turn(chat.db, agent.name), data)


def _start(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    agent.set_state("active")
    agent.background = agent.queue[0].reply is None
    agent.task = asyncio.create_task(_run(chat, agent))
    # not a `finally` in the task: one cancelled before its first step never runs any of it
    agent.task.add_done_callback(lambda task: _finished(chat, agent, task))


async def _run(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    while agent.queue and not agent.released:
        agent.caller, agent.background = None, agent.queue[0].reply is None
        try:
            ending = await _turn(chat, agent)
        except Exception:  # the one waiting for it must not wait for ever
            if agent.name != live.ROOT:
                _answer(
                    chat,
                    agent,
                    _Ending("", "Protean could not run it: see its log."),
                )
            raise
        if agent.name != live.ROOT:
            _answer(chat, agent, ending)
            row = store.agent(chat.db, agent.name)
            assert row
            if not row.persistent:
                await _release(chat, agent.name)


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
    # what was sent while it was ending or stopping starts the next turn
    if agent.queue and not error and not agent.released:
        _start(chat, agent)
        return
    agent.set_state("released" if agent.released else "idle")
    if agent.compact_asked:  # asked too late for this turn
        if agent.released:
            agent.compact_asked = False
        else:
            _ask_later(chat, agent)
    if not _hooks(chat, agent).pending:  # else the last hook says it is done
        agent.publish("done")
    live.rest(chat)


def _answer(chat: live.LiveChat, agent: live.LiveAgent, ending: _Ending) -> None:
    """Give a sub-agent's reply to its parent: as the result of the call that waits for it, else as
    a note that wakes the parent."""
    said = subagents.reply_text(
        ending.text, ending.failed, subagents.running_below(chat, agent.name)
    )
    caller, agent.caller = agent.caller, None
    if caller:
        _resolve(caller, Outcome(said, "error" if ending.failed else "ok"))
        return
    row = store.agent(chat.db, agent.name)
    assert row and row.parent
    note = subagents.finished_note(agent.name, said)
    _give(chat, chat.agent(row.parent), _noted(note))


def _resolve(future: asyncio.Future | None, outcome: Outcome) -> None:
    if future and not future.done():  # the one waiting may itself have been stopped
        future.set_result(outcome)


async def _halt(
    chat: live.LiveChat, names: list[str], note: str, why: str = "was stopped."
) -> None:
    """Stop what these instances are doing and their background commands. What waited to reach
    them is written down, whoever waits for a reply of theirs is told, and so is a parent among
    them of what it started in the background (`why`)."""
    chat.halting.update(names)
    try:
        taken: list[tuple[live.LiveAgent, list[live.Queued]]] = []
        stopping = []
        background = []  # the instances that owed their parent a reply
        for name in names:
            if not (agent := chat.agents.get(name)):
                continue
            if name != live.ROOT and agent.task and agent.background:
                background.append(name)
            taken.append((agent, agent.queue))
            agent.queue = []
            _show_queue(agent)
            task = agent.task
            if task and not task.done() and task is not asyncio.current_task():
                if not task.cancelling():  # once: twice would cut its cleaning up short
                    agent.note = note
                    task.cancel()
                stopping.append(task)
        if stopping:
            await asyncio.wait(stopping)
        for agent, queue in taken:
            _resolve(agent.caller, NO_REPLY)
            agent.caller = None
            for item in queue:
                _resolve(item.reply, NO_REPLY)
                if item.note:
                    _write(chat, agent, item.note)
                elif agent.name != live.ROOT:  # a parent's message stays in its history
                    content = [TextBlock(text=item.text)]
                    _write(
                        chat,
                        agent,
                        UserData(content=content, background=item.background),
                    )
        for name in background:
            row = store.agent(chat.db, name)
            if row and row.parent in names:
                _write(chat, chat.agent(row.parent), subagents.lost_note(name, why))
        killed = [j for j in chat.jobs.values() if j.agent in names and j.running]
        await asyncio.gather(*(jobs.stop(j) for j in killed))
        for job in killed:
            _write(chat, chat.agent(job.agent), subagents.job_note(chat, job, why))
    finally:
        chat.halting.subtract(names)
        for name in names:  # after what it was doing was closed, a compaction too
            if (agent := chat.agents.get(name)) and not chat.halting[name]:
                held, agent.held = agent.held, []
                for late in held:
                    _write(chat, agent, late)


async def _release(chat: live.LiveChat, name: str) -> None:
    """The instance is gone for good, with everything under it; their histories stay."""
    names = [name, *subagents.descendants(chat.db, name)]
    await _halt(chat, names, context.PARENT_STOPPED)
    for each in names:
        row = store.agent(chat.db, each)
        assert row
        if row.released is None:
            _end_hooks(chat, chat.agent(each))
            _mark_released(chat, each)
    await asyncio.gather(*(servers.release_instance(chat.id, n) for n in names))


def _mark_released(chat: live.LiveChat, name: str) -> None:
    store.release(chat.db, name)
    agent = chat.agent(name)
    agent.released = True
    agent.set_state("released")


def _job_ended(chat_id: str, job: jobs.Job) -> None:
    """A command ended by itself: the instance that started it is told, and woken for it."""
    if job.stopped:
        return
    chat = live.load(chat_id)
    agent = chat.agent(job.agent)
    if not agent.released:
        _give(chat, agent, _noted(subagents.job_note(chat, job)))
    live.rest(chat)


def _hooks(chat: live.LiveChat, agent: live.LiveAgent) -> hooks.AgentHooks:
    return hooks.of(
        chat.id,
        agent.name,
        functools.partial(_record_hook, chat.id, agent.name),
        functools.partial(_hooks_done, chat.id, agent.name),
    )


def _end_hooks(chat: live.LiveChat, agent: live.LiveAgent) -> None:
    """agentEnd for an instance being released."""
    try:
        setup = agent_setup.load(chat.family, agent.template)
    except AppError, OSError, ValueError:
        setup = None
    _hooks(chat, agent).released(
        setup.hooks if setup else None,
        store.last_turn(chat.db, agent.name),
        context.ran(chat.db, agent.name),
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
    # calls on instances apply in the order the reply made them
    order: asyncio.Lock = field(default_factory=asyncio.Lock)

    def record(self, data: EntryData) -> None:
        self.chat.record(self.agent, self.number, data)


@dataclass(frozen=True)
class _Ending:
    """How a turn ended, as the parent of a sub-agent is told."""

    text: str
    failed: str | None = None


def _ending(reply: AssistantData) -> _Ending:
    texts = [b.text for b in reply.content if isinstance(b, TextBlock)]
    match reply.stop:
        case "max_tokens":
            failed = "its reply was cut off at the output limit."
        case "refusal":
            failed = "the provider refused to answer."
        case "error":
            failed = reply.error.message if reply.error else "it could not reply."
        case "interrupted":
            failed = "it was stopped."
        case _:
            failed = None
    return _Ending("\n".join(texts).strip(), failed)


async def _turn(chat: live.LiveChat, agent: live.LiveAgent) -> _Ending:
    number = store.last_turn(chat.db, agent.name) + 1
    agent.set_state("active")
    try:
        setup = agent_setup.load(chat.family, agent.template)
    except (AppError, OSError, ValueError) as exc:  # the turn ends saying why
        _deliver(chat, agent, number)
        reply = _cannot_run(exc)
        chat.record(agent, number, reply)
        _ended(chat, agent)
        return _ending(reply)
    turn = _Turn(chat, agent, number, setup, _hooks(chat, agent))
    turn.hooks.use(setup.hooks, number)
    began = time.monotonic()
    said: str | None = None  # the turn's input, while the turn is going
    try:
        await turn.hooks.begin(ran_before=context.ran(chat.db, agent.name))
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
        return _ending(reply)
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
    served, listed = [], []
    if not context.has_run(chat.db, agent.name):
        served, listed = await _served(turn)
    else:
        # compacted first: what follows is said after the summary
        await _compact_if_due(turn)
        for spec in turn.setup.servers:
            running = servers.existing(spec, chat.id, agent.name)
            if running and running.ended:
                _down(agent, spec.entry.id, "it stopped.")
    background = subagents.may_background(chat.db, agent.name)
    for data in context.before_turn(
        chat.db, agent.name, turn.setup, served, listed, background
    ):
        turn.record(data)
    if not agent.checked:  # once after the chat is opened
        agent.checked = True
        for note in subagents.lost(chat, agent.name):
            turn.record(note)
    _write_notices(turn)
    await changes(chat, agent)


async def _served(turn: _Turn) -> tuple[list[ToolDef], list[str]]:
    """The tools of the agent's servers, each started for it, and the servers that gave them; one
    that cannot be started is left out."""
    if not turn.setup.servers:
        return [], []
    turn.agent.set_state("waiting")
    found = await asyncio.gather(*(_list(turn, s) for s in turn.setup.servers))
    turn.agent.set_state("active")
    given = list(zip(turn.setup.servers, found, strict=True))
    return (
        [tool for _, tools in given if tools is not None for tool in tools],
        [spec.entry.id for spec, tools in given if tools is not None],
    )


async def _list(turn: _Turn, spec: servers.Spec) -> list[ToolDef] | None:
    """A server's tools, starting it if need be; None when it cannot."""
    server = servers.server(spec, turn.chat.id, turn.agent.name)
    try:
        found = mcp_tools.definitions(spec.entry, await server.tools())
    except Failure as failed:
        _down(turn.agent, spec.entry.id, failed.message)
    except Exception as exc:  # one server's surprise must not end the turn
        log.exception(
            "The tools of the MCP server %s could not be listed", spec.entry.id
        )
        _down(turn.agent, spec.entry.id, server.hide(f"{type(exc).__name__}: {exc}"))
    else:
        _up(turn.agent, spec.entry.id)
        return found
    return None


# ---- compaction --------------------------------------------------------------------------------------------


async def _compact_if_due(turn: _Turn) -> None:
    """Compact before the next request if it was asked for or would reach the threshold. One
    that was asked for while the agent was idle starts here; one that was cut off is closed."""
    chat, agent = turn.chat, turn.agent
    if start := compaction.unfinished(chat.db, agent.name):
        if compaction.waiting(chat.db, agent.name):
            await _compact(turn, start.data.reason, begun=True)
            return
        turn.record(CompactEndData())
    if agent.compact_asked:
        await _compact(turn, "manual")
    elif compaction.due(
        chat.db, agent.name, turn.setup.compact_at, [q.text for q in agent.queue]
    ):
        await _compact(turn, "threshold")


async def _compact(turn: _Turn, reason: CompactReason, *, begun: bool = False) -> bool:
    """Replace the older history with a summary, then take the latest prompt and tools and say
    again what the agent has and what runs. Returns whether it got a summary."""
    chat, agent = turn.chat, turn.agent
    agent.compact_asked = False
    agent.set_state("active")
    told = {
        "reason": "manual" if reason == "manual" else "automatic",
        "tokens_before": compaction.request_size(chat.db, agent.name),
    }
    began = time.monotonic()
    if not begun:
        turn.record(CompactStartData(reason=reason))
    _show_asked(chat, agent)

    def ended(error: str | None) -> dict[str, Any]:
        return {
            **told,
            "tokens_after": compaction.request_size(chat.db, agent.name),
            "success": error is None,
            "error": error,
            "duration_ms": round((time.monotonic() - began) * 1000),
        }

    try:
        await turn.hooks.fire("preCompact", told)
        result, error = await compaction.summarize(
            chat,
            agent.name,
            turn.setup,
            adapter_for(turn.setup.target),
            turn.record,
        )
    except asyncio.CancelledError:
        turn.record(CompactEndData())  # closed: the history is as it was
        turn.hooks.later("postCompact", ended("It was stopped."))
        raise
    except Exception:  # a fault of Protean's own: the history stays as it is
        log.exception(
            "The history of %s of chat %s was not compacted", agent.name, chat.id
        )
        result, error = CompactEndData(), "Protean could not compact it: see its log."
    turn.record(result)
    if result.text is not None:
        await _take_latest(turn)
        await changes(chat, agent)
    await turn.hooks.fire("postCompact", ended(error))
    return result.text is not None


async def _take_latest(turn: _Turn) -> None:
    """After a compaction: the latest prompt and tools, what the agent has, and what still runs."""
    chat, agent = turn.chat, turn.agent
    in_use = store.prompt_in_use(chat.db, agent.name)
    known = mcp_tools.listed(in_use)
    agent.set_state("waiting")

    async def latest(spec: servers.Spec) -> list[ToolDef] | None:
        """Asked of a server that runs, or is new; one that does not run keeps its tools."""
        running = servers.existing(spec, chat.id, agent.name)
        before = spec.entry.id in known
        if before and (running is None or running.ended):
            return mcp_tools.kept(spec.entry, in_use.tools or [])
        tools = await _list(turn, spec)
        if tools is None and before:
            return mcp_tools.kept(spec.entry, in_use.tools or [])
        return tools

    found = await asyncio.gather(*(latest(s) for s in turn.setup.servers))
    agent.set_state("active")
    given = list(zip(turn.setup.servers, found, strict=True))
    for data in context.after_compaction(
        chat.db,
        agent.name,
        turn.setup,
        [tool for _, tools in given if tools is not None for tool in tools],
        [spec.entry.id for spec, tools in given if tools is not None],
        subagents.may_background(chat.db, agent.name),
    ):
        turn.record(data)
    if running := subagents.still_running(chat, agent.name, turn.setup):
        turn.record(context.note("running", running))


async def _steps(turn: _Turn) -> AssistantData:
    """Replies and their tool calls, until a reply calls none; that one is returned."""
    retried = False  # this request, after compacting because it was too large
    while True:
        reply = await _reply(turn)
        too_large = reply.error is not None and reply.error.code == "context_overflow"
        if too_large and not retried and await _compact(turn, "overflow"):
            retried = True
            continue
        retried = False
        calls = [b for b in reply.content if isinstance(b, ToolCallBlock)]
        if not calls or reply.stop not in ("tool_use", "max_tokens"):
            return reply
        if reply.stop == "tool_use":
            await _run_calls(turn, calls)
        else:
            for call in calls:
                _record_result(turn, call, Outcome(NOT_RUN, "error"), 0)
        _write_notices(turn)
        await _compact_if_due(turn)
        _deliver(turn.chat, turn.agent, turn.number)


def _deliver(chat: live.LiveChat, agent: live.LiveAgent, turn: int) -> str:
    """Write what waits; returns its text. A second call that waits for a reply is left for a turn
    of its own."""
    taken: list[live.Queued] = []
    while agent.queue:
        if reply := agent.queue[0].reply:
            if agent.caller:
                break
            agent.caller, agent.background = reply, False
        taken.append(agent.queue.pop(0))
    if not taken:
        return ""
    for item in taken:
        content = [TextBlock(text=item.text)]
        data = item.note or UserData(content=content, background=item.background)
        chat.record(agent, turn, data)
    _show_queue(agent)
    return "\n\n".join(item.text for item in taken)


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
    call: ToolCallBlock,
    tool: ToolDef | None,
    setup: agent_setup.Setup,
    background: bool,
) -> str | None:
    """Why a call is not run. What the agent may do now counts, not only what it was told."""
    if tool is None:
        return f"There is no tool named “{call.name}”."
    if tool.source == "mcp":
        spec = setup.server(tool.server or "")
        if spec is None or tool.original in (spec.entry.disabled_tools or []):
            return "This tool is turned off for this agent."
    elif tool.name == "bash" and not setup.bash:
        return "Bash is turned off for this agent."
    if call.invalid_args is not None:
        return f"The arguments were not a JSON object: {call.invalid_args[:500]}"
    if tool.source == "builtin" and tool.name == "bash":
        command = call.args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "bash needs `command`: a non-empty string."
        asked = call.args.get("background")
        if asked is not None and not isinstance(asked, bool):
            return "`background` is true or false."
        if asked and not background:
            return (
                "You cannot run commands in the background: you, and every agent above you, "
                "would have to be persistent."
            )
    return None


def _hook_tool(tool: ToolDef, setup: agent_setup.Setup) -> dict[str, Any]:
    """A tool as a hook is told of it: an MCP one by the name the family gives it, and its server."""
    if tool.source != "mcp":
        source = "family" if tool.name in builtin_tools.FAMILY else "harness"
        return {"source": source, "name": tool.name}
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
        background = subagents.may_background(turn.chat.db, agent.name)
        if refused := _refusal(call, tool, turn.setup, background):
            outcome = Outcome(refused, "error")
        else:
            assert tool
            used = {
                "id": call.call_id,
                "tool": _hook_tool(tool, turn.setup),
                "input": call.args,
            }
            if tool.source == "builtin" and tool.name in builtin_tools.FAMILY:
                async with turn.order:
                    await turn.hooks.fire("preToolUse", used)
                    applied, detail = await _apply(turn, call)
                if isinstance(applied, asyncio.Future):
                    applied = await applied
                outcome = replace(applied, detail=detail)
            elif tool.source == "mcp":
                await turn.hooks.fire("preToolUse", used)
                outcome = await _call_server(turn, tool, call.args)
            elif call.args.get("background"):
                await turn.hooks.fire("preToolUse", used)
                outcome = _start_job(turn, call.args["command"])
            else:
                await turn.hooks.fire("preToolUse", used)
                running.command = bash.Command(
                    call.args["command"],
                    env=child_env(turn.setup.env),
                    timeout=turn.setup.bash_timeout,
                    takes=turn.setup.target.takes,
                    on_output=lambda text: pieces.add("output", text),
                )
                outcome = await running.command.run()
                if running.command.timed_out and background:
                    outcome = replace(outcome, text=f"{outcome.text}\n{TRY_BACKGROUND}")
    except asyncio.CancelledError:
        if running.command:
            outcome = running.command.stopped()
        elif used:
            outcome = Outcome("The call was stopped before it finished.", "interrupted")
        if used:
            turn.hooks.later("postToolUse", _used(turn, used, outcome, [], began))
        raise
    except subagents.Refused as refused:
        outcome = Outcome(str(refused), "error")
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


async def _apply(
    turn: _Turn, call: ToolCallBlock
) -> tuple[Outcome | asyncio.Future, dict[str, Any]]:
    """Do what a call about sub-agents and commands asks, and what its result says it was about.
    A call that waits for a reply gives the future of its result."""
    chat, name, args = turn.chat, turn.agent.name, call.args
    match call.name:
        case "create" | "resume":
            make = subagents.create if call.name == "create" else subagents.resume
            sent = make(chat, name, turn.setup, args)
            reply = None
            if not sent.background:
                reply = asyncio.get_running_loop().create_future()
            message = live.Queued(
                uuid.uuid4().hex,
                sent.text,
                background=sent.background,
                reply=reply,
            )
            _give(chat, chat.agent(sent.to), message)
            detail = {"agent": sent.to, "background": sent.background}
            return (reply or Outcome(sent.said, "ok")), detail
        case "get_state":
            said = subagents.state(chat, name, turn.setup, args.get("name"))
            return Outcome(said, "ok"), {}
        case "stop":
            return await _stop_one(turn, args)
        case _:  # delete
            row = subagents.mine(chat.db, name, subagents.string(args, "name"))
            if row.released is not None:
                raise subagents.Refused(f"“{row.name}” was deleted already.")
            await _release(chat, row.name)
            said = "Deleted it and all its background jobs and agents."
            return Outcome(said, "ok"), {"agent": row.name}


async def _stop_one(
    turn: _Turn, args: dict[str, Any]
) -> tuple[Outcome, dict[str, Any]]:
    """`stop`: a background command, or an instance with everything under it."""
    chat, name = turn.chat, turn.agent.name
    target = subagents.string(args, "name")
    delete = subagents.flag(args, "delete", False)
    if jobs.ID.fullmatch(target):
        if delete:
            raise subagents.Refused("`delete` is for instances, not commands.")
        if target not in subagents.commands(chat, name):
            raise subagents.Refused(f"You have no background command “{target}”.")
        job = chat.jobs.get(target)
        if job and job.running:
            await jobs.stop(job)
            return Outcome(f"Stopped {target}.", "ok"), {"job": target}
        return Outcome("It is not running.", "ok"), {"job": target}
    row = subagents.mine(chat.db, name, target)
    if row.released is not None:
        raise subagents.Refused(f"“{target}” was deleted.")
    if delete:
        await _release(chat, target)
        said = "Deleted it and all its background jobs and agents."
    else:
        names = [target, *subagents.descendants(chat.db, target)]
        working = any(
            (found := chat.agents.get(n)) and found.task for n in names
        ) or any(j.agent in names and j.running for j in chat.jobs.values())
        await _halt(chat, names, context.PARENT_STOPPED)
        said = "Stopped it, with everything under it." if working else "It was idle."
    return Outcome(said, "ok"), {"agent": target}


def _start_job(turn: _Turn, command: str) -> Outcome:
    chat = turn.chat
    job = jobs.start(
        chat.folder,
        turn.agent.name,
        command,
        child_env(turn.setup.env),
        functools.partial(_job_ended, chat.id),
    )
    chat.jobs[job.id] = job
    said = (
        f"Started in the background as {job.id}. Its output goes to {job.log}. "
        "You are told when it ends."
    )
    return Outcome(said, "ok", detail={"job": job.id, "command": command})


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
    detail = dict(outcome.detail)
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
