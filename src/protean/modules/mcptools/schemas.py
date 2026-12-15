"""What the tools endpoint answers with."""

from typing import Any

from pydantic import Field

from protean.core.schemas import CamelModel


class Param(CamelModel):
    name: str
    type: str | None = (
        None  # "string", "integer", "string | null", "array of string"...
    )
    required: bool = False
    description: str = ""


class Tool(CamelModel):
    name: str
    description: str = ""
    params: list[Param] = Field(default_factory=list)


class Tools(CamelModel):
    """The tools an MCP server lists, as it lists them now. Nothing here is stored."""

    server: str | None = None  # what the server calls itself: "name 1.2.3"
    tools: list[Tool]


def _type(schema: Any) -> str | None:
    """A short type for a property of a tool's input schema."""
    if not isinstance(schema, dict):
        return None
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(str(k) for k in kind)
    if kind == "array":
        item = _type(schema.get("items"))
        return f"array of {item}" if item else "array"
    if isinstance(kind, str):
        return kind
    options = [
        t for o in schema.get("anyOf") or schema.get("oneOf") or [] if (t := _type(o))
    ]
    if options:
        return " | ".join(dict.fromkeys(options))
    return "enum" if "enum" in schema else None


def params_of(schema: dict[str, Any]) -> list[Param]:
    """What a tool takes, from the top level of its input schema: required ones first."""
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return []
    required = set(schema.get("required") or [])
    found = [
        Param(
            name=str(name),
            type=_type(each),
            required=name in required,
            description=(each.get("description") or "")
            if isinstance(each, dict)
            else "",
        )
        for name, each in properties.items()
    ]
    return sorted(found, key=lambda p: not p.required)
