"""An issue: one problem (or piece of advice) about a family, and where it is.

The backend finds issues when a draft is autosaved, when it is opened and when it is saved, and the
UI uses `kind`, `agent_id`, `item_id`, `field` and `name` to point at the exact place: the agent's
box on the canvas, the tab, the MCP server or skill, the field. A person reads `message`.

    kind       what it is about: the family, an agent, an MCP server, a skill or a hook
    agent_id   the agent (for an agent, and for the MCP servers and skills it has)
    item_id    the MCP server, skill or hook
    field      the field of that thing, by its name in family.json ("command", "url", "serverEnv",
               "env", "action", "cwd" ...), or "folder" for the folder of a skill or MCP server
    name       for a list of names (serverEnv, clientHeaders, env): which variable or header
"""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import ValidationError

from protean.core.schemas import CamelModel

MAX_FROM_ERROR = 50  # a family that is wrong everywhere need not list every mistake


class Issue(CamelModel):
    severity: Literal["error", "warning"]
    message: str
    kind: Literal["family", "agent", "mcp", "skill", "hook"]
    agent_id: str | None = None
    item_id: str | None = None
    field: str | None = None
    name: str | None = None

    def dump(self) -> dict[str, Any]:
        """As the API sends it."""
        return self.model_dump(by_alias=True, exclude_none=True)


def _item(seq: Any, index: Any) -> Any:
    ok = isinstance(seq, list) and isinstance(index, int) and 0 <= index < len(seq)
    return seq[index] if ok else None


def _id(thing: dict) -> str | None:
    return thing["id"] if isinstance(thing.get("id"), str) else None


def _field(thing: dict, rest: list) -> dict[str, Any]:
    """The field an error is about, and for a list of names which name."""
    if not rest or not isinstance(rest[0], str):
        return {"field": None}
    where: dict[str, Any] = {"field": rest[0]}
    names = thing.get(rest[0])
    if len(rest) > 1 and isinstance(names, list):
        name = _item(names, rest[1])
        if isinstance(name, str):
            where["name"] = name
    return where


def locate(raw: Any, loc: tuple) -> dict[str, Any]:
    """Which part of the family a pydantic error location points at. The ids come from the raw
    document: a draft that is still being typed may have an id that is empty or wrong."""
    family = {
        "kind": "family",
        "field": loc[0] if loc and isinstance(loc[0], str) else None,
    }
    if not loc or not isinstance(raw, dict):
        return family
    head, rest = loc[0], list(loc[1:])
    if head == "hooks":
        hook = _item(raw.get("hooks"), rest[0]) if rest else None
        if not isinstance(hook, dict):
            return family
        return {"kind": "hook", "item_id": _id(hook), **_field(hook, rest[1:])}
    if head != "agents":
        return family
    agent = raw.get("agents")
    while isinstance(agent, dict) and len(rest) >= 2 and rest[0] == "sub-agents":
        child = _item(agent.get("sub-agents"), rest[1])
        if not isinstance(child, dict):
            break
        agent, rest = child, rest[2:]
    if not isinstance(agent, dict):
        return family
    where: dict[str, Any] = {"agent_id": _id(agent)}
    if len(rest) > 1 and rest[0] in ("mcps", "skills"):
        item = _item(agent.get(rest[0]), rest[1])
        if isinstance(item, dict):
            kind = "mcp" if rest[0] == "mcps" else "skill"
            return {
                "kind": kind,
                **where,
                "item_id": _id(item),
                **_field(item, rest[2:]),
            }
    field = rest[0] if rest and isinstance(rest[0], str) else None
    return {"kind": "agent", **where, "field": field}


def _message(error: Mapping[str, Any]) -> str:
    if error["type"] == "missing":
        return "This is required."
    if error["type"] == "extra_forbidden":
        return "This is not allowed here."
    return error["msg"].removeprefix("Value error, ")


def from_error(raw: Any, exc: ValidationError) -> list[Issue]:
    """The issues behind a failed validation of `raw`, each pointing at its place. An error about
    a list that names the items it means (repeated ids or names) becomes one issue per item."""
    found: list[Issue] = []
    for error in exc.errors():
        loc = tuple(error["loc"])
        ctx = error.get("ctx") or {}
        indexes = ctx.get("indexes")
        listed = [(*loc, i) for i in indexes] if isinstance(indexes, list) else [loc]
        hint = None  # the field a repeated item is wrong in
        if isinstance(indexes, list):
            if loc[-1:] == ("sub-agents",):
                hint = "name"
            elif loc[-1:] in (("skills",), ("mcps",)) or "id" in ctx:
                hint = "id"
        for where in listed:
            place = locate(raw, where)
            if place.get("field") is None and hint:
                place["field"] = hint
            found.append(Issue(severity="error", message=_message(error), **place))
    return found[:MAX_FROM_ERROR]
