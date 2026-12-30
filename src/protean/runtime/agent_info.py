"""What an agent actually runs with on this device: what the person changed (family/settings.py),
and the default for everything else, from config.py, the catalogue, the family's agent tree and the
connection marked default. `AgentInfo` is what the editor is told of it.

`issues` says whether this device is ready to run a family: every agent needs a connection and a
model, a typed model (one the catalogue does not list) its context window too, one that has tools
a model that can call them, and every number must be in range.
"""

from protean import config
from protean.core.errors import AppError
from protean.core.schemas import CamelModel
from protean.family import settings as settings_store
from protean.family.folder import agent_dicts
from protean.family.issue import Issue
from protean.family.settings import AgentConfig
from protean.providers import catalogue
from protean.providers import connections as connections_store

KIND = "settings"


class AgentInfo(CamelModel):
    """The parts of an agent's runtime that only the backend can work out. `connection_id`, `model`
    and `context_window` are the ones in use (the person's or the default), None when there is none.
    `default_effort` applies while none is chosen, and `efforts` is empty for a model that cannot
    reason. `bash_locked` says why Bash cannot be turned off, or None."""

    connection_id: str | None
    model: str | None
    context_window: int | None
    known_model: bool  # the catalogue lists `model`, so its context window is known
    model_deprecated: bool
    default_effort: str
    efforts: list[str]
    compaction_tokens: int | None  # None with no known window
    tool_budget_tokens: int | None
    bash_locked: str | None
    color: str


def bash_on(cfg: AgentConfig, *, has_skills: bool) -> bool:
    if has_skills:
        return True
    return config.DEFAULT_BASH if cfg.bash is None else cfg.bash


def budget_pct(cfg: AgentConfig) -> float:
    return cfg.tool_budget_pct or config.DEFAULT_TOOL_BUDGET_PCT


def _provider_of(connection_id: str | None) -> str | None:
    if not connection_id:
        return None
    try:
        return connections_store.get(connection_id).provider
    except AppError:
        return None  # the connection was deleted


def resolve(agent_id: str, cfg: AgentConfig, *, has_skills: bool) -> AgentInfo:
    default = connections_store.default_connection()
    connection_id = cfg.connection_id or (default.id if default else None)
    model = cfg.model or (default.default_model if default else None)
    known = catalogue.find(_provider_of(connection_id) or "", model or "")

    window = None
    if known is not None:
        window = known.limit.context
    elif cfg.context_window and cfg.context_window > 0:
        window = cfg.context_window

    effort = config.DEFAULT_EFFORT
    if not cfg.model and default and default.default_effort:
        effort = default.default_effort
    reasons = known is None or known.reasoning

    pct = (
        config.DEFAULT_COMPACTION_PCT
        if cfg.compaction_pct is None
        else cfg.compaction_pct
    )
    return AgentInfo(
        connection_id=connection_id,
        model=model,
        context_window=window,
        known_model=known is not None,
        model_deprecated=known is not None and known.deprecated,
        default_effort=effort,
        efforts=list(config.EFFORTS) if reasons else [],
        compaction_tokens=min(
            round(window * pct / 100),
            window - min(config.RESERVE_TOKENS, window // 2),
        )
        if window
        else None,
        tool_budget_tokens=round(window * budget_pct(cfg) / 100) if window else None,
        bash_locked="On because this agent has skills." if has_skills else None,
        color=settings_store.color_of(cfg, agent_id),
    )


def _out_of_range(cfg: AgentConfig) -> list[tuple[str, str]]:
    """(field, message) for every number that cannot be used."""
    found = []
    if cfg.context_window is not None and cfg.context_window < 1:
        found.append(("contextWindow", "The context window must be at least 1."))
    for field, value in (
        ("compactionPct", cfg.compaction_pct),
        ("toolBudgetPct", cfg.tool_budget_pct),
    ):
        if value is not None and not 0 < value <= 100:
            found.append((field, "Use a percentage above 0, up to 100."))
    active = cfg.max_active_instances
    if active is not None and active < 1:
        found.append(("maxActiveInstances", "At least 1."))
    background = cfg.max_background_instances
    if background is not None and background < 0:
        found.append(("maxBackgroundInstances", "0 or more."))
    elif (background if background is not None else config.DEFAULT_MAX_BACKGROUND) > (
        active if active is not None else config.DEFAULT_MAX_ACTIVE
    ):
        found.append(
            (
                "maxBackgroundInstances",
                "Background agents cannot be more than active agents.",
            )
        )
    if cfg.bash_timeout_seconds is not None and cfg.bash_timeout_seconds < 1:
        found.append(("bashTimeoutSeconds", "At least 1 second."))
    return found


def _has_tools(agent: dict, cfg: AgentConfig) -> bool:
    return bool(
        agent.get("mcps")
        or agent.get("sub-agents")
        or bash_on(cfg, has_skills=bool(agent.get("skills")))
    )


def _cannot_call(info: AgentInfo) -> bool:
    """Whether the catalogue says the model in use cannot call tools."""
    known = catalogue.find(_provider_of(info.connection_id) or "", info.model or "")
    return known is not None and not known.tools


def issues(scope: settings_store.Scope, name: str, family_doc: dict) -> list[Issue]:
    found: list[Issue] = []
    connections = {c.id for c in connections_store.connections()}
    for agent in agent_dicts(family_doc):
        agent_id = agent.get("id")
        if not isinstance(agent_id, str):
            continue
        cfg = settings_store.read(scope, name, agent_id)
        info = resolve(agent_id, cfg, has_skills=bool(agent.get("skills")))

        def add(
            field: str,
            message: str,
            item_id: str | None = None,
            agent_id: str = agent_id,
        ) -> None:
            found.append(
                Issue(
                    severity="error",
                    kind=KIND,
                    agent_id=agent_id,
                    item_id=item_id,
                    field=field,
                    message=message,
                )
            )

        if info.connection_id is None:
            add(
                "connectionId",
                "No model connection: set one here, or set a default model in the Models tab.",
            )
        elif info.connection_id not in connections:
            add(
                "connectionId",
                "The connection this agent used was deleted: choose another.",
            )
        elif info.model is None:
            add(
                "model",
                "No model name: set one here, or set a default model in the Models tab.",
            )
        elif info.context_window is None and cfg.context_window is None:
            add(
                "contextWindow",
                "This model is not in the catalogue: set its context window by hand.",
            )
        if _has_tools(agent, cfg) and _cannot_call(info):
            add(
                "model",
                "This model cannot call tools, and this agent has some (Bash, MCP servers or "
                "sub-agents): choose another model.",
            )
        for field, message in _out_of_range(cfg):
            add(field, message)
        servers = {m.get("id") for m in agent.get("mcps") or [] if isinstance(m, dict)}
        for server, seconds in cfg.mcp_timeouts.items():
            if server in servers and seconds < 1:
                add("timeout", "A tool call timeout is at least 1 second.", server)
    return found
