"""Runtime settings, this device's own, for a family's agents. Never in family.json; see
`protean.configuration`."""

from fastapi import APIRouter

from protean import config
from protean.configuration import store
from protean.configuration.schemas import AgentConfig, Effective
from protean.core.errors import INVALID_REQUEST, NOT_FOUND, AppError
from protean.core.patterns import ConnectionId, ItemId, Name
from protean.core.storage import read_json
from protean.family.folder import agent_dicts
from protean.models import store as models_store
from protean.modules.configuration.schemas import UsageOut

router = APIRouter(prefix="/configuration", tags=["configuration"])


def _family_doc(name: str) -> dict:
    """The agent tree of the open draft, or (no draft) the saved family. Either way it is the
    tree this device's settings are for: the two share one configuration folder."""
    for root in (config.DRAFTS_DIR, config.FAMILIES_DIR):
        doc = read_json(root / name / "family.json")
        if doc is not None:
            return doc
    raise AppError(404, NOT_FOUND, f"There is no family or draft named “{name}”.")


def _agents(doc: dict) -> dict[str, bool]:
    """Every agent id of `doc`, with whether it has skills (for the Bash lock)."""
    return {
        agent["id"]: bool(agent.get("skills"))
        for agent in agent_dicts(doc)
        if isinstance(agent.get("id"), str)
    }


def _family_names() -> list[str]:
    """Every family or draft on this machine, once each."""
    names: set[str] = set()
    for root in (config.FAMILIES_DIR, config.DRAFTS_DIR):
        if root.is_dir():
            names |= {
                p.name
                for p in root.iterdir()
                if not p.name.startswith(".") and (p / "family.json").is_file()
            }
    return sorted(names)


@router.get("/families/{name}", response_model=dict[str, Effective])
async def get_family_configuration(name: Name) -> dict[str, Effective]:
    """Every agent of `name`, resolved: what this device has set, or would use by default."""
    agents = _agents(_family_doc(name))
    store.ensure_colors(name, list(agents))
    return {
        agent_id: store.resolve(
            name, agent_id, store.read(name, agent_id), has_skills=has_skills
        )
        for agent_id, has_skills in agents.items()
    }


@router.put("/families/{name}/agents/{agent_id}", response_model=Effective)
async def set_agent_configuration(
    name: Name, agent_id: ItemId, body: AgentConfig
) -> Effective:
    """Replace what is stored for one agent entirely: a field left out of `body` goes back to its
    default. 404 when `agent_id` is not (or no longer) part of the family."""
    agents = _agents(_family_doc(name))
    if agent_id not in agents:
        raise AppError(404, NOT_FOUND, f"“{agent_id}” is not an agent of “{name}”.")
    effective = store.resolve(name, agent_id, body, has_skills=agents[agent_id])
    if effective.max_background_instances.value > effective.max_active_instances.value:
        raise AppError(
            422,
            INVALID_REQUEST,
            "Background agents cannot be more than active agents.",
        )
    store.write(name, agent_id, body)
    return effective


@router.get("/colors", response_model=dict[str, dict[str, str]])
async def get_colors() -> dict[str, dict[str, str]]:
    """Every agent's colour, by family or draft name: what the canvas and a family card's picture
    both use, so an agent is the same colour everywhere. Assigns one, once, to any agent that has
    none yet."""
    return {
        name: store.ensure_colors(name, list(_agents(_family_doc(name))))
        for name in _family_names()
    }


@router.get("/usage/{connection_id}", response_model=UsageOut)
async def get_usage(connection_id: ConnectionId) -> UsageOut:
    """Where a connection is used, for the confirmation before it is removed."""
    is_default = (
        default := models_store.default_connection()
    ) is not None and default.id == connection_id
    direct: dict[str, int] = {}
    via_default: dict[str, int] = {}
    for name in _family_names():
        agents = _agents(_family_doc(name))
        stored = store.read_all(name)
        d = sum(
            1
            for aid in agents
            if stored.get(aid, AgentConfig()).connection_id == connection_id
        )
        v = (
            sum(1 for aid in agents if not stored.get(aid, AgentConfig()).connection_id)
            if is_default
            else 0
        )
        if d:
            direct[name] = d
        if v:
            via_default[name] = v
    return UsageOut(direct=direct, via_default=via_default)
