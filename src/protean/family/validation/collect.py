"""Every issue a family has, found without raising: what the schema objects to, folders that are
not there yet, values that are not set, and advice.

It runs whenever a draft is opened or autosaved (so the canvas can show what is wrong while the
family is being built) and when a draft is saved (so a failed save can say exactly what, and
where). A draft may be half-typed, so the family is a plain dict and nothing here assumes it is
valid. Errors stop a save; advice (warnings) does not.
"""

import re
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from protean.core.patterns import ID_PATTERN
from protean.family import issue, prompt_sections, values
from protean.family.folder import agent_dicts
from protean.family.issue import Issue
from protean.family.schemas import Family
from protean.family.validation import integrity


def _ok(*ids: Any) -> bool:
    """Ids become folder names: look for a folder only when every id is a plain one."""
    return all(isinstance(i, str) and re.fullmatch(ID_PATTERN, i) for i in ids)


def schema_issues(family: Any) -> list[Issue]:
    """What the schema objects to, each complaint pointing at its place."""
    try:
        Family.model_validate(family)
    except ValidationError as exc:
        return issue.from_error(family, exc)
    return []


def file_issues(folder: Path, family: dict, prompts: bool = False) -> list[Issue]:
    """Folders that family.json lists and `folder` lacks: a skill's (and the SKILL.md in it), and
    the `cwd` folder of a harness-managed MCP server and of a hook. With `prompts`, prompt files
    too (a draft writes them on every autosave, so only a save looks for them)."""
    found: list[Issue] = []

    def lacks(message: str, **where: Any) -> None:
        found.append(Issue(severity="error", message=message, **where))

    for agent in agent_dicts(family):
        agent_id = agent.get("id")
        if (
            prompts
            and _ok(agent_id)
            and not (folder / "prompts" / f"{agent_id}.md").is_file()
        ):
            lacks(
                f"prompts/{agent_id}.md is missing.",
                kind="agent",
                agent_id=agent_id,
                field="prompt",
            )
        for item in agent.get("skills") or []:
            item_id = item.get("id") if isinstance(item, dict) else None
            if not _ok(agent_id, item_id):
                continue
            where = folder / "skills" / str(agent_id) / str(item_id)
            if not where.is_dir():
                message = "The skill’s folder (with its SKILL.md) is not uploaded yet."
            elif not (where / "SKILL.md").is_file():
                message = "The skill’s folder has no SKILL.md."
            else:
                continue
            lacks(
                message,
                kind="skill",
                agent_id=agent_id,
                item_id=item_id,
                field="folder",
            )
        for kind, key in (("mcp", "mcps"), ("hook", "hooks")):
            for item in agent.get(key) or []:
                if not isinstance(item, dict) or (
                    kind == "mcp" and item.get("managedBy") != "harness"
                ):
                    continue  # an external MCP server has no folder
                cwd = item.get("cwd")
                if (
                    cwd
                    and _ok(agent_id, cwd)
                    and not (folder / key / str(agent_id) / str(cwd)).is_dir()
                ):
                    lacks(
                        f"The folder {key}/{agent_id}/{cwd}/ is not uploaded yet.",
                        kind=kind,
                        agent_id=agent_id,
                        item_id=item.get("id"),
                        field="cwd",
                    )
    return found


def value_issues(scope: values.Scope, name: str, family: dict) -> list[Issue]:
    """Names that family.json lists and the keys folder has no value for."""
    return [
        Issue(
            severity="error",
            message=f"{field_name} needs a value.",
            kind=kind,
            agent_id=agent_id,
            item_id=item_id,
            field=field,
            name=field_name,
        )
        for kind, agent_id, item_id, field, field_name in values.lacking(
            scope, name, family
        )
    ]


def prompt_issues(family: dict, prompts: dict[str, str]) -> list[Issue]:
    """Agents with no instructions: they stop a save (not an import, which only needs the file)."""
    found: list[Issue] = []
    for agent in agent_dicts(family):
        agent_id = agent.get("id") if isinstance(agent.get("id"), str) else None
        # The blocks Protean writes (sub-agents, tools, skills) are not instructions.
        own = prompt_sections.without_blocks(prompts.get(agent_id or "") or "")
        if not own.strip():
            found.append(
                Issue(
                    severity="error",
                    kind="agent",
                    agent_id=agent_id,
                    field="prompt",
                    message="No prompt yet: the agent has no instructions.",
                )
            )
    return found


def advice(family: dict) -> list[Issue]:
    """Things worth fixing that do not stop a save."""
    found: list[Issue] = []
    for agent in agent_dicts(family):
        agent_id = agent.get("id") if isinstance(agent.get("id"), str) else None

        def note(field: str, message: str, agent_id: str | None = agent_id) -> None:
            found.append(
                Issue(
                    severity="warning",
                    kind="agent",
                    agent_id=agent_id,
                    field=field,
                    message=message,
                )
            )

        if not str(agent.get("name") or "").strip():
            note("name", "Give it a name: a parent calls its sub-agents by name.")
    for agent in agent_dicts(family):
        hooks = [h for h in agent.get("hooks") or [] if isinstance(h, dict)]
        shared = integrity.shared_groups(
            (h.get("id", ""), h.get("event", ""), h.get("action", ""), h.get("cwd"))
            for h in hooks
        )
        for group in shared:
            for hook_id, _ in group:
                others = ", ".join(f"“{i}”" for i, _ in group if i != hook_id)
                found.append(
                    Issue(
                        severity="warning",
                        kind="hook",
                        agent_id=agent.get("id"),
                        item_id=hook_id or None,
                        field="action",
                        message=f"Runs the same command as {others} for another event: it gets a different event each time.",
                    )
                )
    return found


def collect(
    folder: Path, family: Any, prompts: dict[str, str], scope: values.Scope, name: str
) -> list[Issue]:
    """All the issues of a draft (`scope` "draft") or a saved family, errors first."""
    if not isinstance(family, dict):
        return schema_issues(family)
    found = [
        *schema_issues(family),
        *file_issues(folder, family),
        *value_issues(scope, name, family),
        *prompt_issues(family, prompts),
        *advice(family),
    ]
    unique = {
        (i.severity, i.kind, i.agent_id, i.item_id, i.field, i.name, i.message): i
        for i in found
    }
    return sorted(unique.values(), key=lambda i: i.severity != "error")
