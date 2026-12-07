"""Work out what adding an import to a draft would do, without writing anything.

Add an import to a draft, under the agent the user chose (`parentId`). Two ways:

append: the import's root becomes a new sub-agent of `parentId`, with its whole tree below it.
Nothing is combined, so nothing can clash.

merge: the import's root is merged into `parentId` itself (which keeps its id and place), and
the rest of the import's tree is added below it. The ids of the two need not match. Anything the
import adds without clashing is added by itself. What clashes is reported, and the user settles
each item: fields (keep the old, take the new, or write your own), and skills or MCP servers
with the same id (drop the imported one, or keep both under another id).

The import's hooks (family level, so they do not depend on `parentId` or the mode) are added
to the draft's. A folder a hook runs in (`cwd`) that the draft already has under the same name
but with different files clashes like a skill: drop the imported one (and its hooks), or keep
both under another name (its hooks follow). The same event, command and folder twice is kept
once, with the env names joined. A hook id the draft already uses gets a free one ("notify-2"),
like an agent's.

Either way, an added agent keeps its id unless the draft already uses it; then it gets a free
one ("lead-2"), and its prompt, skills and MCP folders follow it.
"""

import filecmp
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from protean import config
from protean.core.errors import (
    INVALID_DRAFT,
    INVALID_REQUEST,
    NOT_FOUND,
    AppError,
)
from protean.family import ignore
from protean.family.schemas import read_family
from protean.family.validation import integrity
from protean.modules.drafts import store
from protean.modules.drafts.merge.schemas import (
    AgentConflict,
    AgentResolution,
    Alias,
    Drop,
    FieldConflict,
    MergeTarget,
)

FIELDS = ("name", "description")  # agent fields that can clash (the prompt is separate)


@dataclass
class _Merge:
    """What one merge works on. `family` and `prompts` are edited in place."""

    # Inputs
    draft_dir: Path  # drafts/<name>/
    import_dir: Path  # imports/<importId>/
    family: dict[str, Any]  # the draft's family.json; the merge edits it
    prompts: dict[str, str]  # the draft's prompts by agent id; the merge edits them
    import_prompts: dict[str, str]  # the import's prompts by (imported) agent id
    resolutions: dict[str, AgentResolution]  # the user's answers, by draft agent id
    agents: dict[str, dict[str, Any]]  # every agent in `family` by id
    merge_root: (
        str | None
    )  # merge mode: the import's root id, which merges into the parent
    # imported id -> the id it gets in the draft, only where the draft already uses the id
    renames: dict[str, str]
    hook_folders: dict[
        str, Drop | Alias
    ]  # the user's answers for clashing hook folders

    # Results, filled in while walking the import
    copies: list[tuple[Path, Path]] = field(
        default_factory=list
    )  # (from import, to draft)
    added: list[str] = field(default_factory=list)  # ids of agents that were added
    merged: list[str] = field(default_factory=list)  # ids of draft agents merged into
    conflicts: list[AgentConflict] = field(default_factory=list)  # still unanswered
    hook_conflicts: list[str] = field(default_factory=list)  # hook folders, unanswered
    hook_renames: dict[str, str] = field(
        default_factory=dict
    )  # imported hook id -> the id it got, when the draft already used it


def _agents(root: Any) -> dict[str, dict[str, Any]]:
    """Every agent in a tree of dicts by id. Raises if two share an id (the merge could not
    tell which one is meant). Autosave does not check that, so a draft can have the problem."""
    found, stack = {}, [root]
    while stack:
        agent = stack.pop()
        if isinstance(agent, dict):
            if agent.get("id") in found:
                raise AppError(
                    422,
                    INVALID_DRAFT,
                    f"Two agents in the draft share the id “{agent.get('id')}”. "
                    "Rename one before adding an import.",
                )
            found[agent.get("id")] = agent
            stack += agent.get("sub-agents") or []
    return found


def _same_folder(a: Path, b: Path) -> bool:
    """Whether two folders hold the same files with the same bytes, not counting what `ignore`
    leaves out (an install or a cache is no difference)."""
    names = sorted(p.relative_to(a) for p in ignore.files(a) if p.is_file())
    if names != sorted(p.relative_to(b) for p in ignore.files(b) if p.is_file()):
        return False
    return all(filecmp.cmp(a / n, b / n, shallow=False) for n in names)


def _blank(value: Any) -> bool:
    """Nothing there yet (a missing or empty field), so there is nothing to clash with."""
    return value is None or value == ""


def _decide(
    res: AgentResolution, conflict: AgentConflict, name: str, old: Any, new: Any
) -> Any:
    """The value to keep. A clash with no answer yet is recorded in `conflict`."""
    if _blank(new) or old == new:  # nothing to add, or both sides agree
        return old
    if _blank(old):  # the draft has nothing: take the import's, no question to ask
        return new
    choice = res.fields.get(name)
    if choice is None:
        conflict.fields.append(FieldConflict(field=name, old=old, new=new))
        return (
            old  # the preview shows the clash; the merge refuses until it is answered
        )
    if choice in ("old", "new"):
        return old if choice == "old" else new
    return choice.custom  # the user's own text


def _alias(fix: Alias, taken: set[str], where: str) -> str:
    """The id the user chose for the imported item, which must not be in use `where`."""
    if fix.alias in taken:
        raise AppError(
            422,
            INVALID_REQUEST,
            f"“{fix.alias}” is already used {where}. Pick another id.",
        )
    return fix.alias


def _merge_lists(
    m: _Merge, old: dict, new: dict, res: AgentResolution, conflict: AgentConflict
) -> None:
    """Skills and MCP servers the import brings to an agent that already exists.

    `old` is the draft agent and `new` the imported one. Their folders are named after their own
    agent ids, so files are read from the import's id and written under the draft's id.
    """
    agent_id, source_id = old["id"], new["id"]
    skills = old.setdefault("skills", [])
    for entry in new.get("skills") or []:
        skill = entry["id"]
        src = m.import_dir / "skills" / source_id / skill
        dst = m.draft_dir / "skills" / agent_id / skill
        mine = next((e for e in skills if e.get("id") == skill), None)
        if mine is None:  # new to this agent: just add it
            skills.append(entry)
            m.copies.append((src, dst))
        elif not dst.is_dir() or _same_folder(src, dst):
            # The same skill. Its environment names are combined; a folder that was listed but
            # never uploaded is taken from the import.
            names = [*(mine.get("env") or []), *(entry.get("env") or [])]
            if names:
                mine["env"] = list(dict.fromkeys(names))
            if not dst.is_dir():
                m.copies.append((src, dst))
        else:  # same id, different files: the user decides
            fix = res.skills.get(skill)
            if fix is None:
                conflict.skills.append(skill)
            elif isinstance(fix, Alias):  # keep both; a drop needs nothing done
                alias = _alias(fix, {e["id"] for e in skills}, f"on {agent_id}")
                skills.append({**entry, "id": alias})
                m.copies.append((src, m.draft_dir / "skills" / agent_id / alias))

    # MCP servers work the same way, but an entry is a settings object, not just an id, and only
    # harness-managed ones have a folder.
    mcps = old.setdefault("mcps", [])
    for entry in new.get("mcps") or []:
        mcp = entry["id"]
        harness = entry.get("managedBy") == "harness"
        src = m.import_dir / "mcps" / source_id / mcp
        dst = m.draft_dir / "mcps" / agent_id / mcp
        mine = next(
            (e for e in mcps if isinstance(e, dict) and e.get("id") == mcp), None
        )
        if mine is None:
            mcps.append(entry)
            if harness:
                m.copies.append((src, dst))
            continue
        # The same server if the settings and (when it has one) its folder are identical.
        same = {k: v for k, v in mine.items() if v is not None} == entry
        if same and (not harness or not dst.is_dir() or _same_folder(src, dst)):
            if harness and not dst.is_dir():
                m.copies.append((src, dst))
            continue
        fix = res.mcps.get(mcp)
        if fix is None:
            conflict.mcps.append(mcp)
        elif isinstance(fix, Alias):
            taken = {e.get("id") for e in mcps if isinstance(e, dict)}
            alias = _alias(fix, taken, f"on {agent_id}")
            mcps.append({**entry, "id": alias})
            if harness:
                m.copies.append((src, m.draft_dir / "mcps" / agent_id / alias))


def _merge_into(m: _Merge, old: dict, new: dict) -> None:
    """Fold the imported agent `new` into the draft agent `old`. `old` keeps its id and place."""
    agent_id, source_id = old["id"], new["id"]
    res = m.resolutions.get(agent_id, AgentResolution())
    conflict = AgentConflict(agent_id=agent_id, imported_id=source_id)
    for name in FIELDS:
        old[name] = _decide(res, conflict, name, old.get(name), new.get(name))
    prompt = _decide(
        res, conflict, "prompt", m.prompts.get(agent_id), m.import_prompts[source_id]
    )
    if prompt:
        m.prompts[agent_id] = prompt
    _merge_lists(m, old, new, res, conflict)
    m.merged.append(agent_id)
    # Only agents with something to settle are listed.
    if conflict.fields or conflict.skills or conflict.mcps:
        m.conflicts.append(conflict)


def _add(m: _Merge, new: dict, parent: dict) -> dict:
    """Add an agent that does not exist yet, as the last sub-agent of `parent`."""
    source_id = new["id"]  # the id in the import; its files are named after it
    agent_id = m.renames.get(source_id, source_id)  # the id it has in the draft
    siblings = parent.setdefault("sub-agents", [])
    # Copy the agent without its children (they are added one by one, with their own checks).
    agent = {k: v for k, v in new.items() if k != "sub-agents"} | {"id": agent_id}
    agent["sub-agents"] = []
    siblings.append(agent)
    m.agents[agent_id] = agent
    m.added.append(agent_id)
    m.prompts[agent_id] = m.import_prompts[source_id]
    # Queue its skill and (harness-managed) MCP folders; nothing is copied until the merge is
    # settled and checked.
    items = [("skills", skill["id"]) for skill in new.get("skills") or []] + [
        ("mcps", mcp["id"])
        for mcp in new.get("mcps") or []
        if mcp.get("managedBy") == "harness"
    ]
    for kind, item in items:
        src = m.import_dir / kind / source_id / item
        m.copies.append((src, m.draft_dir / kind / agent_id / item))
    return agent


def _place(m: _Merge, new: dict, parent: dict) -> None:
    """Put `new` into the draft under `parent`, then do the same for everything below it.

    `here` is the draft agent that now stands for `new`: the parent itself when `new` is the root
    being merged, otherwise a freshly added agent. Parents are handled before their children.
    """
    if new["id"] == m.merge_root:  # combine it with the parent; nothing new to add
        here = parent
        _merge_into(m, here, new)
    else:
        here = _add(m, new, parent)
    for child in new.get("sub-agents") or []:
        _place(m, child, here)


def _free_id(wanted: str, taken: set[str]) -> str:
    """`wanted`, or the first free "wanted-2", "wanted-3", ..."""
    n = 2
    free = wanted
    while free in taken:
        free = f"{wanted}-{n}"
        n += 1
    return free


def _merge_hooks(m: _Merge, new_hooks: list[dict[str, Any]]) -> None:
    """Add the import's hooks, and copy the folders they run in."""
    hooks = m.family.get("hooks") or []
    mine = {h["cwd"] for h in hooks if isinstance(h, dict) and h.get("cwd")}
    target: dict[
        str, str | None
    ] = {}  # imported folder -> its name here; None: left out
    for cwd in dict.fromkeys(h["cwd"] for h in new_hooks if h.get("cwd")):
        src = m.import_dir / "hooks" / cwd
        dst = m.draft_dir / "hooks" / cwd
        target[cwd] = cwd
        if cwd not in mine or not dst.is_dir():
            m.copies.append(
                (src, dst)
            )  # new to the draft, or listed but never uploaded
        elif not _same_folder(src, dst):
            fix = m.hook_folders.get(cwd)
            if fix is None:
                m.hook_conflicts.append(cwd)
                target[cwd] = None
            elif isinstance(fix, Alias):
                taken = mine | {t for t in target.values() if t}
                alias = _alias(fix, taken, "by another hook folder")
                target[cwd] = alias
                m.copies.append((src, m.draft_dir / "hooks" / alias))
            else:
                target[cwd] = None
    ids = {h["id"] for h in hooks if isinstance(h, dict) and h.get("id")}
    for entry in new_hooks:
        folder = target[entry["cwd"]] if entry.get("cwd") else None
        if entry.get("cwd") and folder is None:
            continue  # its folder is left out, and so is the hook
        entry = {k: v for k, v in entry.items() if k != "cwd"} | (
            {"cwd": folder} if folder else {}
        )
        key = (entry["event"], entry["action"], entry.get("cwd"))
        twin = next(
            (
                h
                for h in hooks
                if isinstance(h, dict)
                and (h.get("event"), h.get("action"), h.get("cwd")) == key
            ),
            None,
        )
        if twin is not None:
            if entry.get("env"):
                twin["env"] = list(
                    dict.fromkeys([*(twin.get("env") or []), *entry["env"]])
                )
            continue
        hook_id = _free_id(entry["id"], ids)
        if hook_id != entry["id"]:
            m.hook_renames[entry["id"]] = hook_id
        ids.add(hook_id)
        hooks.append({**entry, "id": hook_id})
    if hooks:
        m.family["hooks"] = hooks


def hook_warnings(m: _Merge) -> list[str]:
    """Advice about the hooks in the merged family: a command shared by events, hooks that got
    another id, and agent ids that changed (a command may check them)."""
    hooks = [h for h in m.family.get("hooks") or [] if isinstance(h, dict)]
    out = integrity.shared_commands(
        (h.get("id", ""), h.get("event", ""), h.get("action", ""), h.get("cwd"))
        for h in hooks
    )
    out += [
        f"The import’s hook “{old}” is now “{new}”: the draft already has a hook with that id."
        for old, new in m.hook_renames.items()
    ]
    if hooks and m.renames:
        changed = ", ".join(f"{old} → {new}" for old, new in m.renames.items())
        out.append(
            f"Agents were renamed ({changed}). A hook command that checks agent ids "
            "may need updating."
        )
    return out


def name_clashes(root: Any) -> list[str]:
    """Agents with two sub-agents of one name (ignoring case): a parent could not tell its tools apart."""
    found, stack = [], [root]
    while stack:
        agent = stack.pop()
        if not isinstance(agent, dict):  # a draft can be half-typed
            continue
        children = [c for c in agent.get("sub-agents") or [] if isinstance(c, dict)]
        seen: set[str] = set()
        for child in children:
            name = str(child.get("name", ""))
            if name.strip().casefold() in seen:
                found.append(
                    f"“{agent.get('name')}” has two sub-agents named “{name}”."
                )
            seen.add(name.strip().casefold())
        stack += children
    return found


def _renames(taken: set[str], tree: dict, merged: str | None) -> dict[str, str]:
    """A free id ("lead-2", "lead-3", ...) for each new agent whose id the draft already uses.

    `taken` is the draft's ids; `merged` is the root being merged into the parent, which becomes
    no agent of its own and keeps no id.
    """
    ids = list(_agents(tree))
    used = taken | set(ids)  # a new id must not collide with either side
    renames = {}
    for agent_id in ids:
        if agent_id in taken and agent_id != merged:
            n = 2
            while f"{agent_id}-{n}" in used:
                n += 1
            renames[agent_id] = f"{agent_id}-{n}"
            used.add(renames[agent_id])
    return renames


def plan(
    name: str,
    target: MergeTarget,
    resolutions: dict,
    hook_folders: dict[str, Drop | Alias],
) -> _Merge:
    """Work out the merge in memory: the new family.json and prompts, the files to copy, what was
    added or merged, and what clashes. Writes nothing, so the preview and the merge share it."""
    draft = store.read(name)
    import_dir = config.IMPORTS_DIR / target.import_id
    if not (import_dir / "family.json").is_file():
        raise AppError(404, NOT_FOUND, "That import is no longer available.")
    imported = read_family(import_dir)
    agents = _agents(draft.family.get("agents"))
    parent = agents.get(target.parent_id)
    if parent is None:
        raise AppError(404, NOT_FOUND, f"The draft has no agent “{target.parent_id}”.")
    m = _Merge(
        draft_dir=config.DRAFTS_DIR / name,
        import_dir=import_dir,
        family=draft.family,
        prompts=draft.prompts,
        import_prompts=integrity.read_prompts(import_dir, imported),
        resolutions=resolutions,
        agents=agents,
        merge_root=None,
        renames={},
        hook_folders=hook_folders,
    )
    # The import as plain dicts shaped like the draft's, so the two can be combined directly.
    tree = imported.agents.model_dump(by_alias=True, exclude_none=True, mode="json")
    if target.mode == "merge":
        m.merge_root = tree["id"]
    m.renames = _renames(set(agents), tree, m.merge_root)
    _place(m, tree, parent)  # walks the whole imported tree
    _merge_hooks(
        m,
        imported.model_dump(by_alias=True, exclude_none=True, mode="json")["hooks"],
    )
    return m
