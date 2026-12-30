"""What an agent does with its sub-agents and background commands: making, forking and resuming
instances, saying what they are doing, and what it is told of them.

This decides what may be done and keeps the records; loop.py starts and stops the tasks. An agent's
instances are its own: it can only see and act on those it created.
"""

import re
import time
from dataclasses import dataclass
from typing import Any

from protean import config
from protean.chat import store
from protean.chat.schemas import Agent as Instance
from protean.chat.schemas import HarnessData, TextBlock, ToolCallBlock
from protean.core.errors import AppError
from protean.family import settings as settings_store
from protean.family.schemas import Agent
from protean.providers.history import shorten
from protean.runtime import agent_setup, context, jobs, live

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
DELIVERED = "Delivered. Its reply reaches you when it finishes."
CREATED = "Created and delivered. Its reply reaches you when it finishes."
QUEUED = "Queued: it is waiting on something. Its reply reaches you when it finishes."
LAST_WORDS = 2_000  # characters of an instance's latest text that get_state shows
LAST_LINES = 20  # and of a command's output


class Refused(Exception):
    """A call that is not done; the message tells the model why."""


@dataclass(frozen=True)
class Send:
    """A message for an instance, and what the call gives when it does not wait for the reply."""

    to: str
    text: str
    background: bool
    said: str


# ---- the family tree of a chat ----------------------------------------------------------------------------


def may_background(db, name: str | None) -> bool:
    """Whether the instance and every instance above it are persistent."""
    while name:
        row = store.agent(db, name)
        if row is None or not row.persistent:
            return False
        name = row.parent
    return True


def descendants(db, name: str) -> list[str]:
    """Every instance under `name`, those of released ones too."""
    below: dict[str, list[str]] = {}
    for row in store.agents(db):
        if row.parent:
            below.setdefault(row.parent, []).append(row.name)
    found: list[str] = []
    todo = [name]
    while todo:
        children = below.get(todo.pop(), [])
        found += children
        todo += children
    return found


def mine(db, caller: str, name: str) -> Instance:
    """The caller's instance `name`, released or not."""
    row = store.agent(db, name)
    if row is None or row.parent != caller:
        raise Refused(f"You have no instance called “{name}”.")
    return row


def _children(db, caller: str) -> list[Instance]:
    return [row for row in store.agents(db) if row.parent == caller]


# ---- create and resume ------------------------------------------------------------------------------------


def create(
    chat: live.LiveChat, caller: str, setup: agent_setup.Setup, args: dict[str, Any]
) -> Send:
    """A new instance for `create`, from a sub-agent or as a fork of one of the caller's."""
    name, source = string(args, "agent_name"), string(args, "from")
    query = string(args, "query")
    persistent = flag(args, "persistent", True)
    if not setup.sub_agents:
        raise Refused("You have no sub-agents.")
    if not NAME.fullmatch(name):
        raise Refused(
            "`agent_name` is letters, digits, “-”, “_” and “.” only, up to 64."
        )
    if name == live.ROOT or jobs.ID.fullmatch(name):
        raise Refused(f"“{name}” is reserved: choose another name.")
    if any(a.name.casefold() == name.casefold() for a in setup.sub_agents):
        raise Refused(f"“{name}” is a sub-agent's name: give the instance another one.")
    if store.agent(chat.db, name):
        raise Refused(
            f"There is already an instance called “{name}” in this chat: names are not used again."
        )
    template = next(
        (a for a in setup.sub_agents if a.name.casefold() == source.casefold()), None
    )
    forked = None
    if template is None:
        forked = store.agent(chat.db, source)
        if forked is None or forked.parent != caller:
            known = ", ".join(a.name for a in setup.sub_agents)
            ours = ", ".join(row.name for row in _children(chat.db, caller)) or "none"
            raise Refused(
                f"“{source}” is neither a sub-agent ({known}) nor one of your instances ({ours})."
            )
        template = _template(setup, forked)
    most, _ = _limits(chat.family, template.id)
    alive = [
        row.name
        for row in store.agents(chat.db)
        if row.parent and row.template == template.id and row.released is None
    ]
    if len(alive) >= most:
        raise Refused(
            f"“{template.name}” has as many instances as it may ({', '.join(alive)}). Delete one "
            "you no longer need, or resume one."
        )
    background = _background(chat, caller, template, args)
    if background:
        _room_in_background(chat, template)
    try:  # one that cannot run is not made, and its name stays free
        agent_setup.load(chat.family, template.id)
    except (AppError, OSError, ValueError) as exc:
        message = exc.message if isinstance(exc, AppError) else str(exc)
        raise Refused(f"“{template.name}” cannot be run: {message}") from None
    store.add_agent(
        chat.db,
        name,
        template.id,
        caller,
        persistent=persistent,
        forked_from=forked.name if forked else None,
        forked_seq=store.step_end(chat.db, forked.name) if forked else None,
    )
    return Send(name, query, background, CREATED)


def resume(
    chat: live.LiveChat, caller: str, setup: agent_setup.Setup, args: dict[str, Any]
) -> Send:
    """A further message for one of the caller's instances."""
    name, query = string(args, "agent_name"), string(args, "query")
    row = mine(chat.db, caller, name)
    if not row.persistent:
        raise Refused(
            f"“{name}” is temporary: it cannot be resumed. Fork it with `create` instead."
        )
    if row.released is not None:
        raise Refused(f"“{name}” was deleted. Fork it with `create` instead.")
    template = _template(setup, row)
    target = chat.agents.get(name)
    busy = target is not None and target.task is not None
    background = _background(chat, caller, template, args)
    if background and not busy:
        _room_in_background(chat, template)
    waiting = busy and target is not None and target.state == "waiting"
    return Send(name, query, background, QUEUED if waiting else DELIVERED)


def _template(setup: agent_setup.Setup, row: Instance) -> Agent:
    found = next((a for a in setup.sub_agents if a.id == row.template), None)
    if found is None:
        raise Refused(
            f"“{row.name}” cannot be used any more: the sub-agent it was made from was removed."
        )
    return found


def _limits(family: str, template: str) -> tuple[int, int]:
    """The most instances of a sub-agent at once, and of them in the background."""
    cfg = settings_store.read("family", family, template)
    background = cfg.max_background_instances
    return (
        cfg.max_active_instances or config.DEFAULT_MAX_ACTIVE,
        config.DEFAULT_MAX_BACKGROUND if background is None else background,
    )


def _background(
    chat: live.LiveChat, caller: str, template: Agent, args: dict[str, Any]
) -> bool:
    asked = args.get("background")
    if asked is not None and not isinstance(asked, bool):
        raise Refused("`background` is true or false.")
    _, most = _limits(chat.family, template.id)
    if not may_background(chat.db, caller):
        if asked:
            raise Refused(
                "You cannot run anything in the background: you, and every agent above you, "
                "would have to be persistent."
            )
        return False
    if asked is None:
        return most > 0
    if asked and most == 0:
        raise Refused(
            f"“{template.name}” may not run in the background: use background=false."
        )
    return asked


def _room_in_background(chat: live.LiveChat, template: Agent) -> None:
    _, most = _limits(chat.family, template.id)
    running = [
        a.name
        for a in chat.agents.values()
        if a.task and a.background and a.template == template.id
    ]
    if len(running) >= most:
        raise Refused(
            f"“{template.name}” runs as many instances in the background as it may "
            f"({', '.join(running)}). Use background=false, or wait for one to finish."
        )


def string(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"`{key}` is needed: a non-empty string.")
    return value.strip()


def flag(args: dict[str, Any], key: str, default: bool) -> bool:
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise Refused(f"`{key}` is true or false.")
    return value


# ---- what an instance replies -----------------------------------------------------------------------------


def running_below(chat: live.LiveChat, name: str) -> int:
    """The instance's commands and sub-agents that are still at work."""
    commands = sum(1 for j in chat.jobs.values() if j.agent == name and j.running)
    agents = sum(
        1
        for row in _children(chat.db, name)
        if (found := chat.agents.get(row.name)) and found.task
    )
    return commands + agents


def reply_text(text: str, failed: str | None, running: int) -> str:
    """What the parent is given of a run."""
    if failed:
        said = f"It failed: {failed}"
        if text:
            said += f"\n\nWhat it had written:\n{text}"
    else:
        said = text or "(no reply)"
    if running:
        what = (
            "command or sub-agent of its is"
            if running == 1
            else "commands and sub-agents of its are"
        )
        said += f"\n\n({running} {what} still running.)"
    return said


def finished_note(name: str, said: str) -> HarnessData:
    text = f"<job_done>\nSub-agent “{name}” has replied:\n\n{said}\n</job_done>"
    return context.note("job_done", text, about=name)


def lost_note(name: str, why: str) -> HarnessData:
    text = f"<job_done>\nSub-agent “{name}” {why}\n</job_done>"
    return context.note("job_done", text, about=name)


def job_note(chat: live.LiveChat, job: jobs.Job, why: str = "") -> HarnessData:
    """That a command is over: `why` when it did not end by itself."""
    how = (
        why or f"finished with exit code {job.exit_code} after {round(job.seconds)} s."
    )
    text = (
        f"<job_done>\nBackground command {job.id} {how}\nCommand: {_short(job.command)}\n"
        f"Output: {job.log}\n</job_done>"
    )
    return context.note("job_done", text, about=job.id)


def _short(command: str) -> str:
    line = " ".join(command.split())
    return line if len(line) <= 200 else f"{line[:200]}…"


# ---- get_state --------------------------------------------------------------------------------------------


def state(
    chat: live.LiveChat, caller: str, setup: agent_setup.Setup, name: Any = None
) -> str:
    """What the caller's instances and commands are doing; with `name`, one in more detail."""
    templates = {a.id: a.name for a in setup.sub_agents}
    children = _children(chat.db, caller)
    started = commands(chat, caller)
    if name is not None:
        if not isinstance(name, str):
            raise Refused("`name` is a string.")
        if name in started:
            return _command_state(chat, name, started[name], detail=True)
        return _instance_state(chat, mine(chat.db, caller, name), templates)
    if not children and not started:
        return "You have no instances and no background commands."
    groups: dict[str, list[str]] = {
        "Foreground instances": [],
        "Background instances": [],
        "Released instances (they can still be forked)": [],
    }
    for row in children:
        line = f"- {row.name} ({templates.get(row.template, row.template)})"
        if row.released is not None:
            groups["Released instances (they can still be forked)"].append(line)
            continue
        kind = "Background" if _in_background(chat, row.name) else "Foreground"
        groups[f"{kind} instances"].append(f"{line}: {_doing(chat, row.name)}")
    parts = [
        f"{title}:\n" + "\n".join(lines) for title, lines in groups.items() if lines
    ]
    if started:
        lines = [
            f"- {_command_state(chat, job_id, command)}"
            for job_id, command in started.items()
        ]
        parts.append("Background commands:\n" + "\n".join(lines))
    return "\n".join(parts)


def _doing(chat: live.LiveChat, name: str) -> str:
    agent = chat.agents.get(name)
    return agent.state if agent and agent.task else "idle"


def _in_background(chat: live.LiveChat, name: str) -> bool:
    """Its group is that of the last call on it."""
    agent = chat.agents.get(name)
    if agent and (waiting := [q for q in agent.queue if q.note is None]):
        return bool(waiting[-1].background)
    last = next(iter(store.latest(chat.db, name, ("user",))), None)
    return bool(last and last.data and last.data.background)


def _instance_state(
    chat: live.LiveChat, row: Instance, templates: dict[str, str]
) -> str:
    kind = "persistent" if row.persistent else "temporary"
    forked = f", forked from {row.forked_from}" if row.forked_from else ""
    now = "released" if row.released is not None else _doing(chat, row.name)
    what = f"an instance of {templates.get(row.template, row.template)}{forked}"
    lines = [f"{row.name}: {what}, {kind}. State: {now}."]
    agent = chat.agents.get(row.name)
    if agent and agent.tools:
        running = ", ".join(
            f"{t.name} {_short(str(t.args.get('command') or ''))}".strip()
            for t in agent.tools.values()
        )
        lines.append(f"Running: {running}")
    said = _last_text(chat, row.name)
    if said:
        if len(said) > LAST_WORDS:
            said = f"…{said[-LAST_WORDS:]}"
        lines.append(f"Its latest text:\n{said}")
    return "\n".join(lines)


def _last_text(chat: live.LiveChat, name: str) -> str:
    for entry in store.latest(chat.db, name, ("assistant",)):
        if entry.data:
            texts = [b.text for b in entry.data.content if isinstance(b, TextBlock)]
            if text := "\n".join(texts).strip():
                return text
    return ""


def commands(chat: live.LiveChat, caller: str) -> dict[str, str]:
    """The background commands the caller started, by id."""
    found = {
        entry.data.detail["job"]: entry.data.detail.get("command", "")
        for entry in store.own(chat.db, caller, ("tool_result",))
        if entry.data and entry.data.name == "bash" and "job" in entry.data.detail
    }
    found |= {j.id: j.command for j in chat.jobs.values() if j.agent == caller}
    return found


def _command_state(
    chat: live.LiveChat, job_id: str, command: str, *, detail: bool = False
) -> str:
    job = chat.jobs.get(job_id)
    log = jobs.path(chat.folder, job_id)
    if job and job.running:
        how = f"running for {round(time.monotonic() - job.started)} s"
    elif job and job.stopped:
        how = "stopped"
    elif job:
        how = f"exited with code {job.exit_code}"
    else:
        how = "ended"
    said = f"{job_id}: {how}. Command: {_short(command)}. Output: {log}"
    if detail:
        try:
            with log.open("rb") as file:
                file.seek(max(0, log.stat().st_size - config.TOOL_OUTPUT_CHARS))
                lines = file.read().decode(errors="replace").splitlines()[-LAST_LINES:]
        except OSError:
            lines = []
        if lines:
            said += "\nLast lines:\n" + shorten("\n".join(lines))
    return said


def still_running(
    chat: live.LiveChat, name: str, setup: agent_setup.Setup
) -> str | None:
    """The instance's commands and sub-agents at work, said again after a compaction."""
    templates = {a.id: a.name for a in setup.sub_agents}
    lines = [
        f"- {_command_state(chat, job.id, job.command)}"
        for job in chat.jobs.values()
        if job.agent == name and job.running
    ]
    lines += [
        f"- Sub-agent {row.name} ({templates.get(row.template, row.template)}): "
        f"{_doing(chat, row.name)}"
        for row in _children(chat.db, name)
        if (found := chat.agents.get(row.name)) and found.task
    ]
    return "\n".join(["<running>", *lines, "</running>"]) if lines else None


# ---- what did not live to report ---------------------------------------------------------------------------


def lost(chat: live.LiveChat, name: str) -> list[HarnessData]:
    """What the instance started before this chat was opened and never heard the end of, as
    happens when Protean closes or crashes: it is told now."""
    waiting: dict[str, int] = {}  # a job or an instance -> the seq of the call
    for entry in store.own(chat.db, name, ("tool_result", "harness")):
        data = entry.data
        if data is None:
            continue
        if isinstance(data, HarnessData):
            if data.about:
                waiting.pop(data.about, None)
            continue
        job, other = data.detail.get("job"), data.detail.get("agent")
        if data.name == "bash" and job:
            if entry.seq <= chat.opened:
                waiting[job] = entry.seq
        elif data.name in ("create", "resume") and other:
            if not data.detail.get("background") or data.status != "ok":
                waiting.pop(other, None)
            elif entry.seq <= chat.opened:
                waiting[other] = entry.seq
        elif data.name in ("stop", "delete"):
            waiting.pop(other or job, None)
    return [_lost(chat, what, seq) for what, seq in waiting.items()]


def _lost(chat: live.LiveChat, what: str, seq: int) -> HarnessData:
    if jobs.ID.fullmatch(what):
        log = jobs.path(chat.folder, what)
        text = (
            f"<job_done>\nBackground command {what} was cut off when Protean closed.\n"
            f"Output: {log}\n</job_done>"
        )
        return context.note("job_done", text, about=what)
    reply = next(iter(store.latest(chat.db, what, ("assistant",))), None)
    data = reply.data if reply and reply.seq > seq else None
    if (
        data
        and data.stop == "end_turn"
        and not any(isinstance(b, ToolCallBlock) for b in data.content)
    ):
        text = "\n".join(b.text for b in data.content if isinstance(b, TextBlock))
        return finished_note(what, reply_text(text, None, 0))
    row = store.agent(chat.db, what)
    if row and row.persistent and row.released is None:
        return lost_note(
            what, "was cut off when Protean closed. Resume it to carry on."
        )
    return lost_note(what, "was cut off when Protean closed, and is gone.")
