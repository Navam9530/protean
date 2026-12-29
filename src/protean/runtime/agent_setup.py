"""What an agent runs with, read at the start of each of its turns: the saved family (never a
draft), this device's settings for it, its model connection and its skills' values."""

from dataclasses import dataclass

from protean import config
from protean.core.errors import INVALID_REQUEST, NOT_FOUND, AppError
from protean.family import settings as settings_store
from protean.family import skills as skill_files
from protean.family import values
from protean.family.folder import read_prompts
from protean.family.schemas import read_family, walk_agents
from protean.family.skills import SkillInfo
from protean.providers import connections
from protean.providers.adapter import Target
from protean.runtime import agent_info


@dataclass(frozen=True)
class Setup:
    template: str  # the agent's id in the family
    instructions: str  # its system prompt
    target: Target
    bash: bool
    bash_timeout: int
    env: dict[str, str]  # its skills' values
    skills: list[SkillInfo]


def load(family: str, template: str | None) -> Setup:
    """The agent `template` of the saved family `family`; None is the root, which is whatever the
    family's root is now. Raises AppError when it cannot run."""
    folder = config.FAMILIES_DIR / family
    if not (folder / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no saved family named “{family}”.")
    tree = read_family(folder).agents
    if template is None:
        agent = tree
    else:
        agent = next((a for a in walk_agents(tree) if a.id == template), None)
    if agent is None:
        raise AppError(
            404, NOT_FOUND, f"The family no longer has the agent “{template}”."
        )

    cfg = settings_store.read("family", family, agent.id)
    info = agent_info.resolve(agent.id, cfg, has_skills=bool(agent.skills))
    if not info.connection_id:
        message = "This agent has no model connection: set one for it, or a default in the Models tab."
        raise AppError(422, INVALID_REQUEST, message)
    if info.connection_id not in {c.id for c in connections.connections()}:
        message = "The connection this agent used was deleted: choose another."
        raise AppError(422, INVALID_REQUEST, message)
    if not info.model:
        message = "This agent has no model name: set one for it, or a default in the Models tab."
        raise AppError(422, INVALID_REQUEST, message)

    held = values.read("family", family).skills.get(agent.id, {})
    env = {
        name: value
        for skill in agent.skills
        for name, value in held.get(skill.id, {}).items()
        if value
    }
    found = (skill_files.read(folder, agent.id, skill.id) for skill in agent.skills)
    return Setup(
        template=agent.id,
        instructions=read_prompts(folder).get(agent.id, "").strip(),
        target=Target(
            connections.get(info.connection_id),
            info.model,
            cfg.effort or info.default_effort,
        ),
        bash=agent_info.bash_on(cfg, has_skills=bool(agent.skills)),
        bash_timeout=cfg.bash_timeout_seconds or config.DEFAULT_BASH_TIMEOUT,
        env=env,
        skills=[s for s in found if s],
    )
