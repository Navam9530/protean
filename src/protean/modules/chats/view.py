"""What the screen is sent of a chat: entries without the providers' own data and with long results
shortened, and what is happening right now."""

from typing import Any

from protean import config
from protean.chat import store
from protean.providers.generate import Try
from protean.providers.history import shorten
from protean.runtime import live, loop


def entry(found: store.Entry, *, full: bool = False) -> dict[str, Any]:
    """An entry; `full` keeps long tool results whole."""
    data = None
    if found.data is not None:
        data = found.data.model_dump(by_alias=True, exclude_none=True)
        for block in data.get("content", []):
            block.pop("native", None)
            if not full and found.type == "tool_result" and block["type"] == "text":
                block["text"] = shorten(block["text"])
        if error := data.get("error"):
            error.pop("native", None)
    return {
        "seq": found.seq,
        "turn": found.turn,
        "type": found.type,
        "data": data,
        "created": found.created,
    }


def history(
    chat: live.LiveChat, agent: str, before: int | None, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """A page of an agent's history, oldest first, and whether there is more before it."""
    found = store.page(chat.db, agent, before, limit + 1)
    return [entry(e) for e in found[-limit:]], len(found) > limit


def page(chat: live.LiveChat, agent: live.LiveAgent) -> dict[str, Any]:
    """What a viewer starts from: the latest entries and what is going on."""
    entries, more = history(chat, agent.name, None, config.PAGE_SIZE)
    return {
        "entries": entries,
        "more": more,
        "state": agent.state,
        "queued": queued(agent.queue),
        "reply": reply(agent.reply),
        "tools": [running(tool) for tool in agent.tools.values()],
        "apply": agent.changed,  # "Apply latest" would change what it is told
        "asked": loop.asked(chat, agent),  # a compaction waits to begin
    }


def reply(trying: Try | None) -> dict[str, Any] | None:
    """The reply being written, as far as it has got."""
    if trying is None:
        return None
    blocks = []
    parts = (trying.blocks, trying.calls, trying.text, trying.thinking)
    for index in sorted(set().union(*parts)):
        if block := trying.blocks.get(index):
            shown = block.model_dump(by_alias=True, exclude_none=True)
            shown.pop("native", None)
        elif index in trying.calls:
            call_id, name, args = trying.calls[index]
            shown = {
                "type": "tool_call",
                "callId": call_id,
                "name": name,
                "argsText": args,
            }
        elif index in trying.text:
            shown = {"type": "text", "text": trying.text[index]}
        else:
            shown = {"type": "thinking", "text": trying.thinking[index]}
        blocks.append({"index": index, **shown})
    return {"attempt": trying.attempt, "blocks": blocks}


def running(tool: live.Running) -> dict[str, Any]:
    command = tool.command
    return {
        "callId": tool.call_id,
        "name": tool.name,
        "args": tool.args,
        "output": command.shown(config.LIVE_OUTPUT_CHARS) if command else "",
        "lines": command.output.lines if command else 0,
    }


def queued(waiting: list[live.Queued]) -> list[dict[str, str]]:
    """The messages not delivered yet; notes of what finished are not shown."""
    return [{"id": m.id, "text": m.text} for m in waiting if m.note is None]


def event(name: str, data: Any) -> dict[str, Any]:
    """The runtime's event, as it is sent."""
    match name:
        case "entry":
            return entry(data)
        case "queued":
            return {"messages": queued(data)}
        case "state":
            return {"state": data}
        case "apply":
            return {"apply": data}
        case "asked":
            return {"asked": data}
        case "done":
            return {}
        case _:
            return data
