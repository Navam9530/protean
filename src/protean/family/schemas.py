"""family.json, schema v1. These models are the single definition of what a valid family is.

Field names in the file are kept as aliases ("sub-agents", "managedBy", ...), so a model dumped
with by_alias=True is exactly what goes back into family.json (and what the UI uses).
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from protean import config
from protean.core.errors import INVALID_FAMILY, AppError
from protean.core.patterns import (
    ENV_NAME_PATTERN,
    FAMILY_VERSION_PATTERN,
    HEADER_NAME_PATTERN,
    ID_PATTERN,
)
from protean.family import issue
from protean.family.hook_events import EVENT_NAMES

ENV_RULE = "environment variable names use letters, digits and _, and do not start with a digit"


def check_id(v: object) -> str:
    """Ids become folder names, so they stay simple and can never point outside the family."""
    if not isinstance(v, str) or not re.match(ID_PATTERN, v):
        raise ValueError("must be lowercase letters, digits and hyphens")
    return v


class _Strict(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


def _names(names: list[str] | None, pattern: str, rule: str) -> list[str] | None:
    """The names of values kept in the keys folder: valid, and each only once."""
    for name in names or []:
        if not re.match(pattern, name):
            raise ValueError(f"“{name}”: {rule}")
    if names and len(set(names)) != len(names):
        raise ValueError("each name can be listed only once")
    return names


def _repeated(keys: list) -> list[int]:
    """The positions of the items whose key appears more than once. An error that names them lets
    a person (and the UI) see which items it means."""
    return [i for i, key in enumerate(keys) if keys.count(key) > 1]


EXTERNAL_MCP = (
    "external MCP servers cannot set transport, command, args, cwd, port, path, scope or "
    "serverEnv"
)


class McpOAuth(_Strict):
    """How to sign in to an http MCP server: Claude Code's `oauth` block. Every part is optional, as
    a server that registers clients by itself needs none. `clientId` is for a server that does not
    (the client's secret, if it has one, is kept with the entry's other values, never here).
    `callbackPort` fixes the port the browser is sent back to, for a client registered with a fixed
    address. `scopes` is what to ask for, one string with spaces, instead of what the server says.
    `authServerMetadataUrl` is where to read the sign-in server's metadata instead of where the
    specs put it (a server whose standard address errors, or a proxy that serves it): the scopes
    that document lists are then asked for, unless `scopes` says otherwise."""

    client_id: str | None = Field(default=None, alias="clientId")
    callback_port: int | None = Field(
        default=None, alias="callbackPort", ge=1024, le=65535
    )
    scopes: str | None = None
    auth_server_metadata_url: str | None = Field(
        default=None, alias="authServerMetadataUrl"
    )

    @field_validator("auth_server_metadata_url")
    @classmethod
    def _https(cls, v: str | None) -> str | None:
        if v is None:
            return v
        parts = urlsplit(v)
        here = parts.scheme == "http" and parts.hostname in (
            "localhost",
            "127.0.0.1",
            "::1",
        )  # a server on this machine, as everywhere else a sign-in goes
        if (
            (parts.scheme != "https" and not here)
            or not parts.hostname
            or any(c.isspace() for c in v)
        ):
            raise ValueError("must be an https address")
        return v

    @field_validator("client_id", "scopes")
    @classmethod
    def _not_blank(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("must not be blank")
        return v


class McpEntry(_Strict):
    id: str
    managed_by: Literal["harness", "external"] = Field(alias="managedBy")
    transport: Literal["http", "stdio"] | None = Field(
        default=None, validate_default=True
    )  # harness only
    command: str | None = Field(
        default=None, validate_default=True
    )  # harness only: the program that starts the server
    args: list[str] | None = None  # harness only: its arguments
    cwd: str | None = (
        None  # harness only: the folder mcps/<agent>/<cwd>/ it runs in and ships with
    )
    url: str | None = Field(default=None, validate_default=True)  # external only
    # harness http only: a fixed port (without one Protean picks) and the endpoint's path
    port: StrictInt | None = None
    path: str | None = None
    # harness only: who shares a server's process
    scope: Literal["instance", "chat", "all"] | None = None
    client_headers: list[str] | None = Field(
        default=None, alias="clientHeaders"
    )  # not for stdio
    server_env: list[str] | None = Field(
        default=None, alias="serverEnv"
    )  # harness only
    oauth: McpOAuth | None = None  # http only: how to sign in
    headers_helper: str | None = Field(
        default=None, alias="headersHelper"
    )  # http only: a command that prints the headers to send, as a JSON object
    disabled_tools: list[str] | None = Field(default=None, alias="disabledTools")
    tool_aliases: dict[str, str] | None = Field(default=None, alias="toolAliases")

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return check_id(v)

    # The rules about which fields go with which kind of server are field validators, not one
    # model validator, so that each error says which field it is about. A field sees the ones
    # declared before it in `info.data`.

    @field_validator("transport")
    @classmethod
    def _transport(cls, v: str | None, info: ValidationInfo) -> str | None:
        managed = info.data.get("managed_by")
        if managed == "external" and v is not None:
            raise ValueError(EXTERNAL_MCP)
        if managed == "harness" and v is None:
            raise ValueError("harness-managed MCP servers need a transport")
        return v

    @field_validator("command")
    @classmethod
    def _command(cls, v: str | None, info: ValidationInfo) -> str | None:
        managed = info.data.get("managed_by")
        if managed == "external" and v is not None:
            raise ValueError(EXTERNAL_MCP)
        if managed == "harness" and not (v or "").strip():
            raise ValueError("harness-managed MCP servers need a command")
        return v

    @field_validator("args")
    @classmethod
    def _args(cls, v: list[str] | None, info: ValidationInfo) -> list[str] | None:
        if info.data.get("managed_by") == "external" and v is not None:
            raise ValueError(EXTERNAL_MCP)
        return v

    @field_validator("cwd")
    @classmethod
    def _cwd(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is None:
            return v
        if info.data.get("managed_by") == "external":
            raise ValueError(EXTERNAL_MCP)
        return check_id(v)

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None, info: ValidationInfo) -> str | None:
        managed, transport = info.data.get("managed_by"), info.data.get("transport")
        if managed == "external" and not v:
            raise ValueError("external MCP servers need a url")
        if managed == "harness" and v:
            if transport == "stdio":
                raise ValueError("stdio MCP servers cannot set url or clientHeaders")
            raise ValueError(
                "harness-managed MCP servers have a port and a path, not a url"
            )
        return v

    @field_validator("port", "path")
    @classmethod
    def _address(cls, v: int | str | None, info: ValidationInfo) -> int | str | None:
        if v is None:
            return v
        if info.data.get("managed_by") == "external":
            raise ValueError(EXTERNAL_MCP)
        if info.data.get("transport") == "stdio":
            raise ValueError("stdio MCP servers have no port or path")
        return v

    @field_validator("port")
    @classmethod
    def _port(cls, v: int | None) -> int | None:
        if v is not None and not 0 < v < 65536:
            raise ValueError("must be a port number, 1 to 65535")
        return v

    @field_validator("path")
    @classmethod
    def _path(cls, v: str | None) -> str | None:
        if v is not None and (not v.startswith("/") or any(c.isspace() for c in v)):
            raise ValueError("must start with / and have no spaces")
        return v

    @field_validator("scope")
    @classmethod
    def _scope(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is not None and info.data.get("managed_by") == "external":
            raise ValueError(EXTERNAL_MCP)
        if v not in (None, "all") and info.data.get("port") is not None:
            raise ValueError(
                "a fixed port can run only one copy: clear the port, or choose all"
            )
        return v

    @field_validator("client_headers")
    @classmethod
    def _headers(cls, v: list[str] | None, info: ValidationInfo) -> list[str] | None:
        if (
            info.data.get("managed_by") == "harness"
            and info.data.get("transport") == "stdio"
            and v is not None
        ):
            raise ValueError("stdio MCP servers cannot set url or clientHeaders")
        return _names(
            v,
            HEADER_NAME_PATTERN,
            "header names use letters, digits and - _ . ~ ! # $ % & ' * + ^ ` |",
        )

    @field_validator("server_env")
    @classmethod
    def _env(cls, v: list[str] | None, info: ValidationInfo) -> list[str] | None:
        if info.data.get("managed_by") == "external" and v is not None:
            raise ValueError(EXTERNAL_MCP)
        return _names(v, ENV_NAME_PATTERN, ENV_RULE)

    @field_validator("oauth", "headers_helper")
    @classmethod
    def _http_only(cls, v: object, info: ValidationInfo) -> object:
        stdio = (
            info.data.get("managed_by") == "harness"
            and info.data.get("transport") == "stdio"
        )
        if v is not None and stdio:
            raise ValueError(
                "stdio MCP servers take their credentials from serverEnv: "
                "only http servers sign in or use a headersHelper"
            )
        return v

    @field_validator("oauth")
    @classmethod
    def _oauth(cls, v: McpOAuth | None, info: ValidationInfo) -> McpOAuth | None:
        names = info.data.get("client_headers") or []
        if v is not None and any(n.lower() == "authorization" for n in names):
            raise ValueError(
                "a server that sends its own Authorization header does not sign in: "
                "use one or the other"
            )
        return v

    @field_validator("headers_helper")
    @classmethod
    def _helper(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("the command is empty")
        return v


def local_url(port: int | None, path: str | None) -> str:
    """The address of an http server Protean runs: on this machine. Without a port (none is fixed,
    or none is picked yet) it is what stays the same from one start to the next."""
    return f"http://localhost{f':{port}' if port else ''}{path or config.MCP_PATH}"


class Skill(_Strict):
    """A skill of an agent: a folder skills/<agent-id>/<id>/, and the names of the environment
    variables its scripts need (the values are kept in the keys folder, never here)."""

    id: str
    env: list[str] | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return check_id(v)

    @field_validator("env")
    @classmethod
    def _env(cls, v: list[str] | None) -> list[str] | None:
        return _names(v, ENV_NAME_PATTERN, ENV_RULE)


class Hook(_Strict):
    """A hook of an agent: when `event` happens to this agent, run `action`, a shell command
    (`sh -c`). `cwd` is the folder hooks/<agent>/<cwd>/ that the command runs in and that ships
    with the family; a hook without one runs in the family folder. `env` is the names of the
    environment variables the command needs (the values are kept in the keys folder, never here),
    by the agent and the hook's id. With `wait` the agent takes no next step until the hook has
    finished."""

    id: str
    event: str
    action: str
    cwd: str | None = None
    env: list[str] | None = None
    wait: StrictBool | None = None

    @field_validator("id", "cwd")
    @classmethod
    def _id(cls, v: str | None) -> str | None:
        return None if v is None else check_id(v)

    @field_validator("event")
    @classmethod
    def _event(cls, v: str) -> str:
        if v not in EVENT_NAMES:
            raise ValueError(
                f"unknown event “{v}”; use one of {', '.join(EVENT_NAMES)}"
            )
        return v

    @field_validator("action")
    @classmethod
    def _action(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must be a command, not empty")
        return v

    @field_validator("env")
    @classmethod
    def _env(cls, v: list[str] | None) -> list[str] | None:
        return _names(v, ENV_NAME_PATTERN, ENV_RULE)


class Agent(_Strict):
    id: str
    name: str
    description: str  # mandatory: a parent reads it to decide when to call the agent (the root's is the family's card)
    mcps: list[McpEntry] = []
    skills: list[Skill] = []
    hooks: list[Hook] = []  # run in the order listed, for each event of this agent
    sub_agents: list[Agent] = Field(default=[], alias="sub-agents")

    @field_validator("description")
    @classmethod
    def _description(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return check_id(v)

    @field_validator("skills")
    @classmethod
    def _skills(cls, v: list[Skill]) -> list[Skill]:
        repeated = _repeated([s.id for s in v])
        if repeated:
            raise PydanticCustomError(
                "duplicate", "lists the same skill twice", {"indexes": repeated}
            )
        return v

    @field_validator("mcps")
    @classmethod
    def _mcps(cls, v: list[McpEntry]) -> list[McpEntry]:
        repeated = _repeated([m.id for m in v])
        if repeated:
            raise PydanticCustomError(
                "duplicate", "lists the same MCP server twice", {"indexes": repeated}
            )
        return v

    @field_validator("hooks")
    @classmethod
    def _hooks(cls, v: list[Hook]) -> list[Hook]:
        ids = [h.id for h in v]
        repeated = _repeated(ids)
        if repeated:
            raise PydanticCustomError(
                "duplicate",
                "two hooks share the id “{id}”",
                {"id": ids[repeated[0]], "indexes": repeated},
            )
        repeated = _repeated([(h.event, h.action, h.cwd) for h in v])
        if repeated:
            raise PydanticCustomError(
                "duplicate",
                "lists the same event, command and folder twice",
                {"indexes": repeated},
            )
        return v

    @field_validator("sub_agents")
    @classmethod
    def _sub_agent_names(cls, v: list[Agent]) -> list[Agent]:
        """A parent calls its sub-agents as tools, so their names must tell them apart."""
        keys = [agent.name.strip().casefold() for agent in v]
        repeated = _repeated(keys)
        if repeated:
            raise PydanticCustomError(
                "duplicate",
                "two sub-agents are named “{name}”; a parent calls them as tools, so each "
                "name must be unique",
                {"name": v[repeated[0]].name, "indexes": repeated},
            )
        return v


class Family(_Strict):
    schema_url: str = Field(alias="$schema")
    schema_version: StrictInt = Field(alias="schemaVersion")
    family_version: str = Field(
        alias="familyVersion"
    )  # separates chats; see family/version.py
    agents: Agent

    @field_validator("schema_version")
    @classmethod
    def _schema_version(cls, v: int) -> int:
        if v > config.SCHEMA_VERSION:
            raise ValueError(
                f"this family uses schema version {v}, but this version of Protean "
                f"supports up to version {config.SCHEMA_VERSION}. Update Protean to use it"
            )
        if v < 1:
            raise ValueError("must be 1 or higher")
        return v  # older versions are accepted: migrate them here when schema 2 exists

    @field_validator("family_version")
    @classmethod
    def _family_version(cls, v: str) -> str:
        if not re.match(FAMILY_VERSION_PATTERN, v):
            raise ValueError("must look like 1.2.3")
        return v

    @model_validator(mode="after")
    def _unique_agent_ids(self) -> Self:
        seen: set[str] = set()
        stack = [self.agents]
        while stack:
            agent = stack.pop()
            if agent.id in seen:
                raise ValueError(f"two agents share the id “{agent.id}”")
            seen.add(agent.id)
            stack += agent.sub_agents
        return self


def walk_agents(root: Agent) -> Iterator[Agent]:
    """The agent and everything below it, parents first."""
    yield root
    for child in root.sub_agents:
        yield from walk_agents(child)


def _invalid(message: str, issues: list[dict] | None = None) -> AppError:
    return AppError(422, INVALID_FAMILY, message, issues)


def read_family(folder: Path) -> Family:
    """Parse <folder>/family.json. Raises INVALID_FAMILY with a message the user can act on."""
    try:
        raw = json.loads((folder / "family.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise _invalid("family.json was not found.") from None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise _invalid(f"family.json is not valid JSON ({exc}).") from exc
    try:
        return Family.model_validate(raw)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(p) for p in e['loc']) or 'family.json'}: "
            f"{e['msg'].removeprefix('Value error, ')}"
            for e in exc.errors()[:5]
        ]
        found = [i.dump() for i in issue.from_error(raw, exc)]
        raise _invalid("family.json is invalid: " + "; ".join(problems), found) from exc
