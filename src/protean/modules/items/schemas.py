"""Request and response bodies for what is inside an agent."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from protean.core.patterns import ID_PATTERN
from protean.core.schemas import CamelModel
from protean.family.folder import Kind


class Value(CamelModel):
    value: str | None  # null: none is kept under that name


class Pasted(CamelModel):
    """The address the browser ended at after signing in, pasted by the person."""

    url: str = Field(min_length=1, max_length=8192)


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


class BuiltInParam(Param):
    conditional: bool = False  # only some instances of the agent get it


class BuiltIn(CamelModel):
    name: str
    description: str = ""
    params: list[BuiltInParam] = Field(default_factory=list)
    conditional: bool = False  # only some instances of the agent get it


class BuiltIns(CamelModel):
    """The tools Protean itself gives an agent, for "Reveal tools"."""

    tools: list[BuiltIn]
    note: str | None = None  # what the marked ones depend on, when some are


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


class RevealRequest(BaseModel):
    """Nothing for the folder of the draft or family itself; kind, agentId and itemId for the one
    of a skill, MCP server or hook of an agent (itemId: the skill's id, or the `cwd` of the server
    or hook)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    kind: Kind | None = None
    agent_id: str | None = Field(None, alias="agentId", pattern=ID_PATTERN)
    item_id: str | None = Field(None, alias="itemId", pattern=ID_PATTERN)

    @model_validator(mode="after")
    def _all_or_none(self) -> RevealRequest:
        if self.kind is None:
            if self.agent_id is not None or self.item_id is not None:
                raise ValueError("agentId and itemId need a kind")
        elif self.item_id is None or self.agent_id is None:
            raise ValueError("kind needs an agentId and an itemId")
        return self
