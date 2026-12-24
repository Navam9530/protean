"""configuration/<family-id>/<agent-id>.json: this device's runtime settings for one agent of one
family. A family and its open draft share one folder (both use the same `<family-id>` name), since
these settings are not part of what a draft or a save carries - editing one changes the other's
runtime too, which is intended: they are the same family, just mid-edit.

Everything here is synchronous with no awaits, like the rest of the family code: each call runs to
completion on the event loop before the next starts.
"""

import random
import shutil
from pathlib import Path

from protean import config
from protean.configuration.schemas import (
    DEFAULT_BASH_TIMEOUT,
    DEFAULT_COMPACTION_PCT,
    DEFAULT_EFFORT,
    DEFAULT_MAX_ACTIVE,
    DEFAULT_MAX_BACKGROUND,
    DEFAULT_TOOL_BUDGET_PCT,
    RESERVE_TOKENS,
    AgentConfig,
    Effective,
    Resolved,
)
from protean.core.errors import AppError
from protean.core.storage import read_json, write_json_atomic
from protean.models import catalogue
from protean.models import store as models_store

BUILTIN_SUMMARY_PROMPT = """Write a checkpoint of the conversation above, so that you can carry on exactly where you stopped, knowing what you have done, what you are doing now and what you must do next. The older messages will be replaced by this checkpoint.

Reply with text only and do not call any tools. Do not carry on with the task or answer anything in the conversation. "User" is whoever gives you your work: a person, or a parent agent. If there is an earlier checkpoint above, update it: keep what is still true, add what is new, move finished work to Done, drop what is resolved. Newer messages win.

Use exactly these sections. Write (none) for an empty one.

## Goal            What the user wants in one or two sentences, then their latest request quoted word for word.
## Requirements    Constraints, preferences and instructions that still apply.
## Done            - [x] Each finished piece of work, with exact paths, ids, commands, results.
## In progress     Exactly what you were doing at this moment, with the files, ids or commands involved.
## Next steps      1. In order; the first is what to do right now.
## Decisions       - What was decided, and why.
## Problems met    - Each error or dead end, and how it was solved or dropped, so it is not repeated.
## Waiting on      - Anything blocked, and for what.
## Agents and jobs Only if you have sub-agents: each live instance by id (asked what, returned what, idle or in background) and running jobs.
## Key facts       - Exact paths, ids, URLs, names, numbers you cannot easily find again.

Rules: terse single-line bullets. Keep exact paths, symbols, commands, error text and identifiers. Do not repeat what can be re-read from files. Keep unanswered user requests in their own words. Keep workflow state such as "edited but not saved". Never mention the summarizing or the compaction. Reply with the summary only."""

# 12 colours, spread round the hue wheel so neighbours in one family are easy to tell apart.
PALETTE: tuple[str, ...] = (
    "#5fa8ff",
    "#ff6b6b",
    "#4df0a8",
    "#ffd23f",
    "#c68bff",
    "#ff8a2b",
    "#5fe3ff",
    "#ff4fd1",
    "#8c97b8",
    "#6f86ff",
    "#f4a83c",
    "#3ddc97",
)


def _folder(family: str) -> Path:
    return config.CONFIGURATION_DIR / family


def _path(family: str, agent_id: str) -> Path:
    return _folder(family) / f"{agent_id}.json"


def read(family: str, agent_id: str) -> AgentConfig:
    """What was changed for this agent, or every field unset if nothing was."""
    return AgentConfig.model_validate(read_json(_path(family, agent_id)) or {})


def read_all(family: str) -> dict[str, AgentConfig]:
    """Every agent of `family` that has a file, by id."""
    folder = _folder(family)
    if not folder.is_dir():
        return {}
    return {
        path.stem: AgentConfig.model_validate(read_json(path) or {})
        for path in sorted(folder.glob("*.json"))
    }


def _compact(data: dict) -> dict:
    """Without a key that says nothing (None or empty), so a file holds only what was changed."""
    return {k: v for k, v in data.items() if v not in (None, [], {})}


def write(family: str, agent_id: str, cfg: AgentConfig) -> AgentConfig:
    """Replace what is stored for this agent with `cfg` entirely (a field left unset is cleared,
    not kept): the caller sends the whole thing, as the editor's autosave does for family.json."""
    data = _compact(cfg.model_dump(by_alias=True, exclude_none=True))
    path = _path(family, agent_id)
    if data:
        write_json_atomic(path, data)
    else:
        path.unlink(missing_ok=True)
    return cfg


def prune(family: str, keep_ids: set[str]) -> None:
    """Remove the files of agents `family` no longer has (renamed or deleted), called at save."""
    folder = _folder(family)
    if not folder.is_dir():
        return
    for path in folder.glob("*.json"):
        if path.stem not in keep_ids:
            path.unlink()
    if not any(folder.iterdir()):
        folder.rmdir()


def delete_family(family: str) -> None:
    shutil.rmtree(_folder(family), ignore_errors=True)


# ---------------------------------------------------------------- colour


def ensure_colors(family: str, agent_ids: list[str]) -> dict[str, str]:
    """A colour for every id in `agent_ids`: what is already stored, plus a random one not yet
    used in this family for any that have none, persisted so it never changes again. Planets in
    the canvas and a family card's picture both read this, so an agent is one colour everywhere."""
    existing = read_all(family)
    used = {cfg.color for cfg in existing.values() if cfg.color}
    out: dict[str, str] = {}
    for agent_id in agent_ids:
        cfg = existing.get(agent_id, AgentConfig())
        if cfg.color:
            out[agent_id] = cfg.color
            continue
        choices = [c for c in PALETTE if c not in used] or list(PALETTE)
        color = random.choice(choices)
        used.add(color)
        write(family, agent_id, cfg.model_copy(update={"color": color}))
        out[agent_id] = color
    return out


# ---------------------------------------------------------------- resolution


def _provider_of(connection_id: str | None) -> str | None:
    if not connection_id:
        return None
    try:
        return models_store.get(connection_id).provider
    except AppError:
        return None  # the connection was deleted


def resolve(
    family: str, agent_id: str, cfg: AgentConfig, *, has_skills: bool
) -> Effective:
    """`cfg` filled in with defaults: the catalogue's numbers for a known model, the connection
    marked default in keys/models.json, and the built-ins otherwise."""
    default = models_store.default_connection()

    connection_id = cfg.connection_id or (default.id if default else None)
    connection_source = "stored" if cfg.connection_id else "default"
    model = cfg.model or (default.default_model if default else None)
    model_source = "stored" if cfg.model else "default"
    catalogue_model = catalogue.find(_provider_of(connection_id) or "", model or "")

    if catalogue_model is not None:
        context_window: int | None = catalogue_model.limit.context
        context_source = "default"
    elif cfg.context_window:
        context_window = cfg.context_window
        context_source = "stored"
    else:
        context_window = None
        context_source = "default"

    reasoning = catalogue_model.reasoning if catalogue_model is not None else True
    effort: Resolved | None = None
    if reasoning:
        if cfg.effort:
            effort = Resolved(value=cfg.effort, source="stored")
        elif model_source == "default" and default and default.default_effort:
            effort = Resolved(value=default.default_effort, source="default")
        else:
            effort = Resolved(value=DEFAULT_EFFORT, source="default")

    pct = (
        cfg.compaction_pct if cfg.compaction_pct is not None else DEFAULT_COMPACTION_PCT
    )
    compaction_tokens = (
        min(round(context_window * pct / 100), max(0, context_window - RESERVE_TOKENS))
        if context_window
        else None
    )

    color = cfg.color or PALETTE[hash(agent_id) % len(PALETTE)]

    if has_skills:
        bash, bash_source = True, "default"
        bash_locked: str | None = "On because this agent has skills."
    else:
        bash = cfg.bash if cfg.bash is not None else True
        bash_source = "stored" if cfg.bash is not None else "default"
        bash_locked = None

    budget = cfg.tool_budget_pct or DEFAULT_TOOL_BUDGET_PCT

    return Effective(
        connection_id=Resolved(value=connection_id, source=connection_source),
        model=Resolved(value=model, source=model_source),
        context_window=Resolved(value=context_window, source=context_source),
        effort=effort,
        compaction_pct=Resolved(
            value=pct, source="stored" if cfg.compaction_pct is not None else "default"
        ),
        compaction_tokens=compaction_tokens,
        summarization_prompt=Resolved(
            value=cfg.summarization_prompt or BUILTIN_SUMMARY_PROMPT,
            source="stored" if cfg.summarization_prompt else "default",
        ),
        color=Resolved(value=color, source="stored" if cfg.color else "default"),
        max_active_instances=Resolved(
            value=cfg.max_active_instances or DEFAULT_MAX_ACTIVE,
            source="stored" if cfg.max_active_instances else "default",
        ),
        max_background_instances=Resolved(
            value=cfg.max_background_instances
            if cfg.max_background_instances is not None
            else DEFAULT_MAX_BACKGROUND,
            source="stored" if cfg.max_background_instances is not None else "default",
        ),
        bash=Resolved(value=bash, source=bash_source),
        bash_locked=bash_locked,
        bash_timeout_seconds=Resolved(
            value=cfg.bash_timeout_seconds or DEFAULT_BASH_TIMEOUT,
            source="stored" if cfg.bash_timeout_seconds else "default",
        ),
        tool_budget_pct=Resolved(
            value=budget, source="stored" if cfg.tool_budget_pct else "default"
        ),
        tool_budget_tokens=round(context_window * budget / 100)
        if context_window
        else None,
        mcp_timeouts=dict(cfg.mcp_timeouts),
        known_model=catalogue_model is not None,
        model_deprecated=catalogue_model is not None and catalogue_model.deprecated,
    )
