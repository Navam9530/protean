"""What the editor is sent besides the family itself: this device's settings of each agent, what
each runs with, the connections and model names to choose from, the sign-ins of the MCP servers,
and what a new agent, server or hook starts as. The editor shows these; it has no defaults of its
own, and needs no other call to open a family."""

from protean import config
from protean.family import settings as settings_store
from protean.family.folder import agent_dicts
from protean.family.hook_events import EVENT_NAMES
from protean.modules.families.schemas import ConnectionChoice, Defaults, Editor
from protean.providers import catalogue
from protean.providers import connections as connections_store
from protean.runtime import agent_info
from protean.runtime.mcp import oauth


def runtime(scope: settings_store.Scope, name: str, family: dict) -> dict:
    """`settings`: what was changed, by agent id. `agents`: what each one runs with."""
    stored = settings_store.read_all(scope, name)
    settings, agents = {}, {}
    for agent in agent_dicts(family):
        agent_id = agent.get("id")
        if not isinstance(agent_id, str):
            continue
        cfg = stored.get(agent_id) or settings_store.AgentConfig()
        settings[agent_id] = cfg.changed()
        agents[agent_id] = agent_info.resolve(
            agent_id, cfg, has_skills=bool(agent.get("skills"))
        )
    return {"settings": settings, "agents": agents}


def opened(scope: settings_store.Scope, name: str, family: dict) -> dict:
    """Everything of an open response that is not the family itself."""
    connections = connections_store.connections()
    return {
        **runtime(scope, name, family),
        "connections": [
            ConnectionChoice(
                id=c.id, label=c.label, provider=c.provider, default=c.default
            )
            for c in connections
        ],
        "models": {c.provider: catalogue.names(c.provider) for c in connections},
        "sign_in": oauth.statuses(scope, name, family),
        "editor": defaults(),
    }


def defaults() -> Editor:
    return Editor(
        runtime=Defaults(
            compaction_pct=config.DEFAULT_COMPACTION_PCT,
            max_active_instances=config.DEFAULT_MAX_ACTIVE,
            max_background_instances=config.DEFAULT_MAX_BACKGROUND,
            bash=config.DEFAULT_BASH,
            bash_timeout_seconds=config.DEFAULT_BASH_TIMEOUT,
            tool_budget_pct=config.DEFAULT_TOOL_BUDGET_PCT,
            mcp_timeout_seconds=config.DEFAULT_MCP_TIMEOUT,
            summarization_prompt=config.BUILTIN_SUMMARY_PROMPT,
        ),
        new_agent=config.NEW_AGENT,
        new_mcp=config.NEW_MCP,
        new_harness_mcp=config.NEW_HARNESS_MCP,
        mcp_path=config.MCP_PATH,
        mcp_scope=config.DEFAULT_MCP_SCOPE,
        new_hook=config.NEW_HOOK,
        hook_events=list(EVENT_NAMES),
        hook_timeout_seconds=config.HOOK_TIMEOUT,
    )
