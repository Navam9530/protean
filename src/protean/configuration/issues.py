"""Whether this device is ready to run a family: every agent needs a connection and a model, and a
typed model (one the catalogue does not know) needs its context window set by hand too. These are
the only configuration problems that block a save; everything else here has a usable default."""

from protean.configuration import store
from protean.family.folder import agent_dicts
from protean.family.issue import Issue
from protean.models import store as models_store

KIND = "settings"


def collect(family: str, family_doc: dict) -> list[Issue]:
    found: list[Issue] = []
    connections = {c.id for c in models_store.connections()}
    for agent in agent_dicts(family_doc):
        agent_id = agent.get("id")
        if not isinstance(agent_id, str):
            continue
        cfg = store.read(family, agent_id)
        effective = store.resolve(
            family, agent_id, cfg, has_skills=bool(agent.get("skills"))
        )
        if effective.connection_id.value is None:
            found.append(
                Issue(
                    severity="error",
                    kind=KIND,
                    agent_id=agent_id,
                    field="connectionId",
                    message="No model connection: set one here, or set a default model in the Models tab.",
                )
            )
        elif effective.connection_id.value not in connections:
            found.append(
                Issue(
                    severity="error",
                    kind=KIND,
                    agent_id=agent_id,
                    field="connectionId",
                    message="The connection this agent used was deleted: choose another.",
                )
            )
        elif effective.model.value is None:
            found.append(
                Issue(
                    severity="error",
                    kind=KIND,
                    agent_id=agent_id,
                    field="model",
                    message="No model name: set one here, or set a default model in the Models tab.",
                )
            )
        elif effective.context_window.value is None:
            found.append(
                Issue(
                    severity="error",
                    kind=KIND,
                    agent_id=agent_id,
                    field="contextWindow",
                    message="This model is not in the catalogue: set its context window by hand.",
                )
            )
    return found
