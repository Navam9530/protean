"""An MCP server's tools as a model is given them, and a call's result as it is kept.

A model sees `<server-id>__<tool>` (the tool's alias where the entry gives one), made to fit what
every provider accepts in a name.
"""

import base64
import binascii
import hashlib
import json
import re
from typing import Any

from protean.chat.schemas import Prompt, ToolDef
from protean.family.schemas import McpEntry
from protean.runtime.bash import Output
from protean.runtime.results import Outcome, attached, media_type

_UNSAFE = re.compile(r"[^a-zA-Z0-9_-]")


def model_name(server_id: str, name: str) -> str:
    """`<server>__<name>`, within 64 letters, digits, `_` and `-`; a changed one ends in a short
    hash of the whole, so that two never clash."""
    full = f"{server_id}__{name}"
    safe = _UNSAFE.sub("_", full)
    if safe == full and len(full) <= 64:
        return full
    return f"{safe[:57]}_{hashlib.sha256(full.encode()).hexdigest()[:6]}"


def definitions(server: McpEntry, tools: list) -> list[ToolDef]:
    """The server's tools (`Described`) the agent is given, without the disabled ones."""
    off = set(server.disabled_tools or [])
    aliases = server.tool_aliases or {}
    return [
        ToolDef(
            name=model_name(server.id, aliases.get(tool.name, tool.name)),
            description=tool.description,
            input_schema={**(tool.schema or {}), "type": "object"},
            source="mcp",
            server=server.id,
            original=tool.name,
        )
        for tool in tools
        if tool.name not in off
    ]


def listed(prompt: Prompt) -> set[str]:
    """The servers whose tools are in what an agent was given."""
    if prompt.servers is not None:
        return set(prompt.servers)
    return {t.server for t in prompt.tools or [] if t.source == "mcp" and t.server}


def kept(server: McpEntry, offered: list[ToolDef]) -> list[ToolDef]:
    """What a server listed before, among the tools an agent was given, as they are given now:
    without those turned off since, and by their names now."""
    from protean.runtime.mcp.client import Described

    described = [
        Described(t.original or t.name, t.description, t.input_schema)
        for t in offered
        if t.source == "mcp" and t.server == server.id
    ]
    return definitions(server, described)


def outcome(result: Any, takes: frozenset[str]) -> Outcome:
    """What a `tools/call` answered: its text, and the images and PDFs a model can be given."""
    said = Output()
    media: list[tuple[str, bytes]] = []

    def add(text: str) -> None:
        said.add((("\n" if said.size else "") + text).encode(errors="replace"))

    def file(encoded: str) -> None:
        try:
            data = base64.b64decode(encoded)
        except binascii.Error:
            data = b""
        # the type is what the bytes are, not what the server calls them
        kind = media_type(data)
        if kind is None:
            add("[A file of a type Protean does not pass on was left out.]")
            return
        label, given = attached(kind, data, takes)
        add(label)
        if given:
            media.append((kind, data))

    texts = 0
    for block in result.content:
        match block.type:
            case "text":
                texts += 1
                add(block.text)
            case "image":
                file(block.data)
            case "audio":
                add("[Audio was left out: a model is not sent it.]")
            case "resource":
                resource = block.resource
                if text := getattr(resource, "text", None):
                    texts += 1
                    add(text)
                else:
                    file(getattr(resource, "blob", ""))
            case "resource_link":
                add(f"[A resource: {block.name} ({block.uri})]")
    if not texts and result.structured_content is not None:
        add(json.dumps(result.structured_content, ensure_ascii=False))
    status = "error" if result.is_error else "ok"
    return Outcome(said.text() or "(no output)", status, media=tuple(media))
