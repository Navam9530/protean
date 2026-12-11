"""Safety checks for autosaved drafts. A draft may be incomplete, but it must never be able to
write outside its own folder, so ids (which become file and folder names) and sizes are checked.
Everything else waits for the full validation at save."""

from pathlib import Path
from typing import Any

from protean.core.errors import INVALID_DRAFT, AppError
from protean.family.folder import kept
from protean.family.schemas import check_id
from protean.family.validation.limits import check_limits


def _bad(message: str) -> AppError:
    return AppError(422, INVALID_DRAFT, message)


def _check_id(value: Any, where: str) -> str:
    try:
        return check_id(value)
    except (TypeError, ValueError) as exc:
        raise _bad(f"{where}: ids use lowercase letters, digits and hyphens.") from exc


def check_draft(
    folder: Path,
    family: dict[str, Any],
    prompts: dict[str, str],
    extra: tuple[int, int] = (0, 0),
) -> None:
    """Raises INVALID_DRAFT (or TOO_LARGE) when the document could not be stored safely.

    `extra` is the (file count, bytes) of files about to be added to the folder (a merge).
    """
    stack = [family.get("agents")]
    while stack:
        agent = stack.pop()
        if not isinstance(agent, dict):
            raise _bad("agents: each agent must be an object.")
        agent_id = _check_id(agent.get("id"), "agents.id")
        for skill in agent.get("skills") or []:
            _check_id(
                skill.get("id") if isinstance(skill, dict) else None,
                f"{agent_id}.skills",
            )
        for mcp in agent.get("mcps") or []:
            mcp = mcp if isinstance(mcp, dict) else {}
            _check_id(mcp.get("id"), f"{agent_id}.mcps")
            if mcp.get("cwd"):  # the folder a server runs in becomes a folder name
                _check_id(mcp["cwd"], f"{agent_id}.mcps.cwd")
        hooks = agent.get("hooks") or []
        if not isinstance(hooks, list):
            raise _bad(f"{agent_id}.hooks: must be a list.")
        for hook in hooks:
            hook = hook if isinstance(hook, dict) else {}
            _check_id(hook.get("id"), f"{agent_id}.hooks")
            if hook.get("cwd"):  # the folder a hook runs in becomes a folder name
                _check_id(hook["cwd"], f"{agent_id}.hooks.cwd")
        stack += agent.get("sub-agents") or []
    for agent_id in prompts:
        _check_id(agent_id, "prompts")

    # The size limits apply to what the family keeps as it will be after this write.
    files = kept(folder, family)
    size = sum(p.stat().st_size for p in files)
    size += len(repr(family).encode()) + sum(len(t.encode()) for t in prompts.values())
    check_limits(len(files) + 1 + len(prompts) + extra[0], size + extra[1])
