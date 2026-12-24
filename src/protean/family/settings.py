"""One agent's runtime settings: how it calls its model and what limits it runs under. Never in
family.json, never published, never exported: they are this device's own choices for this family,
kept in `configuration/<drafts|families>/<family-id>/<agent-id>.json`. They live as the values of
the keys folder do (family/values.py): made with a draft, copied into the draft when a saved family
is edited, and the draft's become the family's when it is saved.

A file holds only what the person changed, and the colour the agent was given. What a field left out
means is worked out in `runtime/agent_info.py`. Numbers out of range are stored as they are and
reported as issues, like a blank description in family.json: refusing them would stop the autosave.

Everything here is synchronous with no awaits, like the rest of the family code: each call runs to
completion on the event loop before the next starts.
"""

import random
import shutil
import uuid
import zlib
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator

from protean import config
from protean.core.schemas import CamelModel
from protean.core.storage import read_json, write_json_atomic

Effort = Literal["low", "medium", "high", "xhigh", "max"]


def check_hex_color(v: str) -> str:
    if not (
        len(v) == 7
        and v[0] == "#"
        and all(c in "0123456789abcdefABCDEF" for c in v[1:])
    ):
        raise ValueError("must be a colour like #rrggbb")
    return v.lower()


class AgentConfig(CamelModel):
    """What was changed for one agent on this device. Every field is optional: absent means
    "use the default". `mcp_timeouts` is by MCP server id, seconds per tool call."""

    connection_id: str | None = None
    model: str | None = None
    context_window: int | None = (
        None  # only read for a model the catalogue does not list
    )
    effort: Effort | None = None
    compaction_pct: float | None = None
    summarization_prompt: str | None = None
    color: str | None = None
    max_active_instances: int | None = None
    max_background_instances: int | None = None
    bash: bool | None = None
    bash_timeout_seconds: int | None = None
    tool_budget_pct: float | None = None
    mcp_timeouts: dict[str, int] = Field(default_factory=dict)

    @field_validator("color")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        return None if v is None else check_hex_color(v)

    @field_validator("model", "summarization_prompt", "connection_id")
    @classmethod
    def _blank(cls, v: str | None) -> str | None:
        return v if v and v.strip() else None  # a blank box is a field left alone

    def changed(self) -> dict:
        """As it is stored and sent: without the keys that say nothing."""
        data = self.model_dump(by_alias=True, exclude_none=True)
        return {k: v for k, v in data.items() if v != {}}


Scope = Literal["draft", "family"]


def folder(scope: Scope, name: str) -> Path:
    part = "drafts" if scope == "draft" else "families"
    return config.CONFIGURATION_DIR / part / name


def read(scope: Scope, name: str, agent_id: str) -> AgentConfig:
    """What was changed for this agent, or every field unset if nothing was."""
    path = folder(scope, name) / f"{agent_id}.json"
    return AgentConfig.model_validate(read_json(path) or {})


def read_all(scope: Scope, name: str) -> dict[str, AgentConfig]:
    """Every agent of the family that has a file, by id."""
    return {
        path.stem: AgentConfig.model_validate(read_json(path) or {})
        for path in sorted(folder(scope, name).glob("*.json"))
    }


def write(
    scope: Scope,
    name: str,
    agent_ids: list[str],
    sent: dict[str, AgentConfig] | None = None,
) -> None:
    """Bring the folder in step with the family's agents. An agent in `sent` is replaced by what was
    sent (a field left unset is cleared); one that is not keeps what it has. Every agent ends up
    with a file and a colour, and the files of agents no longer there are removed."""
    have = read_all(scope, name)
    wanted = {i: (sent or {}).get(i) or have.get(i) or AgentConfig() for i in agent_ids}
    for agent_id, cfg in wanted.items():
        if not cfg.color and agent_id in have:  # not sent back yet: it keeps its colour
            wanted[agent_id] = cfg.model_copy(update={"color": have[agent_id].color})
    used = {cfg.color for cfg in wanted.values() if cfg.color}
    for agent_id, cfg in wanted.items():
        if not cfg.color:
            free = [c for c in config.PALETTE if c not in used] or list(config.PALETTE)
            color = random.choice(free)
            used.add(color)
            cfg = cfg.model_copy(update={"color": color})
        path = folder(scope, name) / f"{agent_id}.json"
        data = cfg.changed()
        if read_json(path) != data:
            write_json_atomic(path, data)
    for path in folder(scope, name).glob("*.json"):
        if path.stem not in wanted:
            path.unlink()


def color_of(cfg: AgentConfig, agent_id: str) -> str:
    """The agent's colour; for one that was given none yet, the same one every time."""
    return (
        cfg.color or config.PALETTE[zlib.crc32(agent_id.encode()) % len(config.PALETTE)]
    )


def delete(scope: Scope, name: str) -> None:
    shutil.rmtree(folder(scope, name), ignore_errors=True)


def fork(name: str) -> None:
    """A new draft of a saved family starts with the family's settings."""
    delete("draft", name)
    if folder("family", name).is_dir():
        shutil.copytree(folder("family", name), folder("draft", name))


def promote(name: str) -> None:
    """Saving: the draft's settings become the family's, and the draft's folder is gone."""
    src, dst = folder("draft", name), folder("family", name)
    if not src.is_dir():
        delete("family", name)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    aside = dst.with_name(f".{name}.old.{uuid.uuid4().hex}")
    if dst.exists():
        dst.rename(aside)
    src.rename(dst)
    shutil.rmtree(aside, ignore_errors=True)
