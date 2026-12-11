"""Integrity checks: a family folder must contain everything its family.json lists.

family.json is the single source of truth. Each check returns what is wrong and leaves it to
the caller to raise or to report it, so a stream can show every problem instead of the first.
"""

from collections.abc import Iterable
from pathlib import Path

from protean.family.schemas import Agent, Family, walk_agents


def folder_paths(folder: Path) -> list[str]:
    """Every file under `folder`, as paths relative to it ("prompts/lead.md")."""
    return [p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()]


def expected_files(paths: Iterable[str]) -> dict[str, bool]:
    """Which of the files a family repo should have are present, given its file paths.

    One definition for the marketplace detail view (paths from the GitHub tree) and for an
    imported folder (paths from disk). LICENSE and README are looked for at the root only.
    """
    paths = list(paths)
    root = [p for p in paths if "/" not in p]
    return {
        "family_json": "family.json" in paths,
        "license": any(
            f.upper().startswith(("LICENSE", "LICENCE", "COPYING")) for f in root
        ),
        "readme": any(f.upper().startswith("README") for f in root),
        "prompts": any(p.startswith("prompts/") for p in paths),
    }


def missing_extras(has: dict[str, bool]) -> list[str]:
    """Warnings for the files that are nice to have: a LICENSE and a README."""
    warnings = []
    if not has["license"]:
        warnings.append(
            "No LICENSE file: the terms for reusing this family are unclear."
        )
    if not has["readme"]:
        warnings.append(
            "No README file: there is no description of what this family does."
        )
    return warnings


def _skill_gaps(folder: Path, agent_id: str, skill_id: str) -> list[str]:
    """What a skill lacks: its folder, or the SKILL.md at the top of the folder it has. Claude
    Code asks for the same file, and nothing in it: every field of its frontmatter is optional."""
    shown = f"skills/{agent_id}/{skill_id}/"
    where = folder / "skills" / agent_id / skill_id
    if not where.is_dir():
        return [shown]
    return [] if (where / "SKILL.md").is_file() else [shown + "SKILL.md"]


def _cwd_gaps(
    folder: Path, kind: str, agent_id: str, cwds: Iterable[str | None]
) -> list[str]:
    """The folders <kind>/<agent>/<cwd>/ that an agent's entries name and the family lacks. Several
    entries may share one folder; an entry with no `cwd` has no folder to miss. Nothing inside a
    folder is checked."""
    return [
        f"{kind}/{agent_id}/{cwd}/"
        for cwd in dict.fromkeys(c for c in cwds if c)
        if not (folder / kind / agent_id / cwd).is_dir()
    ]


def check_agent(folder: Path, agent: Agent) -> dict[str, list[str]]:
    """Missing files for one agent, by check:
    {"prompt": [...], "skills": [...], "mcps": [...], "hooks": [...]}."""
    prompt = f"prompts/{agent.id}.md"
    return {
        "prompt": [] if (folder / prompt).is_file() else [prompt],
        "skills": [
            path
            for skill in agent.skills
            for path in _skill_gaps(folder, agent.id, skill.id)
        ],
        "mcps": _cwd_gaps(
            folder,
            "mcps",
            agent.id,
            (m.cwd for m in agent.mcps if m.managed_by == "harness"),
        ),
        "hooks": _cwd_gaps(folder, "hooks", agent.id, (h.cwd for h in agent.hooks)),
    }


def missing(folder: Path, family: Family) -> list[str]:
    """Every file or folder family.json needs and the folder lacks."""
    return [
        path
        for agent in walk_agents(family.agents)
        for paths in check_agent(folder, agent).values()
        for path in paths
    ]


def shared_groups(
    hooks: Iterable[tuple[str, str, str, str | None]],
) -> list[list[tuple[str, str]]]:
    """The hooks that run the same command (in the same folder) for more than one event, from the
    (id, event, action, cwd) of each hook: one list of (id, event) per command."""
    runs: dict[tuple[str, str | None], list[tuple[str, str]]] = {}
    for hook_id, event, action, cwd in hooks:
        runs.setdefault((action, cwd), []).append((hook_id, event))
    return [g for g in runs.values() if len({event for _, event in g}) > 1]


def shared_commands(
    agent_id: str, hooks: Iterable[tuple[str, str, str, str | None]]
) -> list[str]:
    """Advice for a command that several hooks of an agent run, for more than one event, from the
    (id, event, action, cwd) of each hook. Only a warning: the family is still valid."""
    out = []
    for group in shared_groups(hooks):
        events = sorted({event for _, event in group})
        ids = ", ".join(f"“{hook_id}”" for hook_id, _ in group)
        out.append(
            f"Hooks {ids} of “{agent_id}” run the same command for {len(events)} events "
            f"({', '.join(events)}). It gets a different event each time: check "
            "the event in its input, or give each event its own command."
        )
    return out


def read_prompts(folder: Path, family: Family) -> dict[str, str]:
    """Each agent's prompt text by agent id. Call after check_agent found no missing prompt."""
    return {
        agent.id: (folder / "prompts" / f"{agent.id}.md").read_text(
            encoding="utf-8", errors="replace"
        )
        for agent in walk_agents(family.agents)
    }


def ignored(folder: Path, family: Family) -> list[str]:
    """Warnings for files that no entry in family.json refers to. They are left out when saving."""
    agents = {a.id: a for a in walk_agents(family.agents)}
    extra: list[str] = []
    if (folder / "prompts").is_dir():
        extra += [
            f"prompts/{f.name}"
            for f in sorted((folder / "prompts").iterdir())
            if f.name.removesuffix(".md") not in agents or not f.name.endswith(".md")
        ]
    for kind in ("skills", "mcps", "hooks"):
        if not (folder / kind).is_dir():
            continue
        for agent_dir in sorted(p for p in (folder / kind).iterdir() if p.is_dir()):
            agent = agents.get(agent_dir.name)
            if agent is None:
                extra.append(f"{kind}/{agent_dir.name}/")
                continue
            listed = {
                "skills": {s.id for s in agent.skills},
                "mcps": {m.cwd for m in agent.mcps if m.cwd},
                "hooks": {h.cwd for h in agent.hooks if h.cwd},
            }[kind]
            extra += [
                f"{kind}/{agent_dir.name}/{c.name}/"
                for c in sorted(agent_dir.iterdir())
                if c.name not in listed
            ]
    return [f"Ignored, not listed in family.json: {path}" for path in extra]
