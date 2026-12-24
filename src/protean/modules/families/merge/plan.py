"""Work out what adding an import to a draft would do, without writing anything.

Add an import to a draft, under the agent the user chose (`parentId`). Two ways:

append: the import's root becomes a new sub-agent of `parentId`, with its whole tree below it.
Nothing is combined, so nothing can clash.

merge: the import's root is merged into `parentId` itself (which keeps its id and place), and
the rest of the import's tree is added below it. The ids of the two need not match. Anything the
import adds without clashing is added by itself. What clashes is reported, and the user settles
each item: fields (keep the old, take the new, or write your own), and skills or MCP servers
with the same id (drop the imported one, or keep both under another id).

The hooks and MCP servers of a merged agent are added to the draft agent's. A folder they run in
(`cwd`) that the agent already has under the same name but with different files clashes like a
skill: drop the imported one (and the entries that use it), or keep both under another name (its
entries follow). For hooks, the same event, command and folder twice is kept once, with the env
names joined, and a hook id the agent already uses gets a free one ("notify-2"), like an agent's.

Either way, an added agent keeps its id unless the draft already uses it; then it gets a free
one ("lead-2"), and its prompt, skill, MCP and hook folders follow it.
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
from protean.modules.families import drafts as store
from protean.modules.families.merge.schemas import (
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

    # Results, filled in while walking the import
    copies: list[tuple[Path, Path]] = field(
        default_factory=list
    )  # (from import, to draft)
    added: list[str] = field(default_factory=list)  # ids of agents that were added
    merged: list[str] = field(default_factory=list)  # ids of draft agents merged into
    conflicts: list[AgentConflict] = field(default_factory=list)  # still unanswered
    hook_renames: list[tuple[str, str, str]] = field(
        default_factory=list
    )  # (agent, imported hook id, the id it got), when the agent already used the id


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

    # MCP servers: an entry is a settings object, not just an id, and a harness-managed one may
    # run in a folder (`cwd`), which is settled like a hook's.
    mcps = old.setdefault("mcps", [])
    new_mcps = new.get("mcps") or []
    folder = _fold_folders(
        m,
        "mcps",
        mcps,
        new_mcps,
        agent_id,
        source_id,
        res.mcp_folders,
        conflict.mcp_folders,
    )
    for entry in new_mcps:
        mcp, cwd = entry["id"], entry.get("cwd")
        if cwd and folder[cwd] is None:
            continue  # its folder is left out, and so is the server
        entry = {**entry, "cwd": folder[cwd]} if cwd else entry
        mine = next(
            (e for e in mcps if isinstance(e, dict) and e.get("id") == mcp), None
        )
        if mine is None:
            mcps.append(entry)
        elif {k: v for k, v in mine.items() if v is not None} != entry:
            fix = res.mcps.get(mcp)
            if fix is None:
                conflict.mcps.append(mcp)
            elif isinstance(fix, Alias):  # keep both; a drop needs nothing done
                taken = {e.get("id") for e in mcps if isinstance(e, dict)}
                alias = _alias(fix, taken, f"on {agent_id}")
                mcps.append({**entry, "id": alias})

    _merge_hooks(m, old, new, res, conflict)


def _fold_folders(
    m: _Merge,
    kind: str,
    mine: list[Any],
    new_entries: list[dict[str, Any]],
    agent_id: str,
    source_id: str,
    fixes: dict[str, Drop | Alias],
    unanswered: list[str],
) -> dict[str, str | None]:
    """Copy the folders (`cwd`) that the imported entries of `kind` run in into the draft agent:
    the name each gets there, or None when it is left out.

    A folder the agent already has under the same name with other files clashes: the user drops
    the imported one, or keeps both under another name (`unanswered` collects the unsettled ones).
    """
    have = {e["cwd"] for e in mine if isinstance(e, dict) and e.get("cwd")}
    target: dict[str, str | None] = {}
    for cwd in dict.fromkeys(e["cwd"] for e in new_entries if e.get("cwd")):
        src = m.import_dir / kind / source_id / cwd
        dst = m.draft_dir / kind / agent_id / cwd
        target[cwd] = cwd
        if cwd not in have or not dst.is_dir():
            m.copies.append(
                (src, dst)
            )  # new to the agent, or listed but never uploaded
        elif not _same_folder(src, dst):
            fix = fixes.get(cwd)
            if fix is None:
                unanswered.append(cwd)
                target[cwd] = None
            elif isinstance(fix, Alias):
                taken = have | {t for t in target.values() if t}
                alias = _alias(fix, taken, f"on {agent_id}")
                target[cwd] = alias
                m.copies.append((src, m.draft_dir / kind / agent_id / alias))
            else:
                target[cwd] = None
    return target


def _free_id(wanted: str, taken: set[str]) -> str:
    """`wanted`, or the first free "wanted-2", "wanted-3", ..."""
    n = 2
    free = wanted
    while free in taken:
        free = f"{wanted}-{n}"
        n += 1
    return free


def _merge_hooks(
    m: _Merge, old: dict, new: dict, res: AgentResolution, conflict: AgentConflict
) -> None:
    """Add the hooks the import's agent has to the draft agent, and copy the folders they run in."""
    agent_id, source_id = old["id"], new["id"]
    hooks = old.setdefault("hooks", [])
    new_hooks = new.get("hooks") or []
    folder = _fold_folders(
        m,
        "hooks",
        hooks,
        new_hooks,
        agent_id,
        source_id,
        res.hook_folders,
        conflict.hook_folders,
    )
    ids = {h["id"] for h in hooks if isinstance(h, dict) and h.get("id")}
    for entry in new_hooks:
        cwd = entry.get("cwd")
        if cwd and folder[cwd] is None:
            continue  # its folder is left out, and so is the hook
        entry = {k: v for k, v in entry.items() if k != "cwd"}
        if cwd:
            entry["cwd"] = folder[cwd]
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
            m.hook_renames.append((agent_id, entry["id"], hook_id))
        ids.add(hook_id)
        hooks.append({**entry, "id": hook_id})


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
    if (
        conflict.fields
        or conflict.skills
        or conflict.mcps
        or conflict.mcp_folders
        or conflict.hook_folders
    ):
        _suggest(conflict, old, new)
        m.conflicts.append(conflict)


def _suggest(conflict: AgentConflict, old: dict, new: dict) -> None:
    """A free name for each thing that clashes, for keeping both."""
    taken = {
        str(e.get(key))
        for agent in (old, new)
        for kind in ("skills", "mcps", "hooks")
        for e in agent.get(kind) or []
        if isinstance(e, dict)
        for key in ("id", "cwd")
        if e.get(key)
    }
    clashing = [
        *conflict.skills,
        *conflict.mcps,
        *conflict.mcp_folders,
        *conflict.hook_folders,
    ]
    for item in clashing:
        conflict.suggested[item] = _free_id(item, taken)
        taken.add(conflict.suggested[item])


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
    # Queue its skill, MCP server and hook folders; nothing is copied until the merge is settled
    # and checked. Several entries may share one folder.
    items = [("skills", skill["id"]) for skill in new.get("skills") or []]
    items += [
        ("mcps", mcp["cwd"])
        for mcp in new.get("mcps") or []
        if mcp.get("managedBy") == "harness" and mcp.get("cwd")
    ]
    items += [
        ("hooks", hook["cwd"]) for hook in new.get("hooks") or [] if hook.get("cwd")
    ]
    for kind, item in dict.fromkeys(items):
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


def hook_warnings(m: _Merge) -> list[str]:
    """Advice about the hooks in the merged family: a command shared by events, hooks that got
    another id, and agent ids that changed (a command may check them)."""
    out: list[str] = []
    has_hooks = False
    for agent in m.agents.values():
        hooks = [h for h in agent.get("hooks") or [] if isinstance(h, dict)]
        has_hooks = has_hooks or bool(hooks)
        out += integrity.shared_commands(
            agent["id"],
            (
                (h.get("id", ""), h.get("event", ""), h.get("action", ""), h.get("cwd"))
                for h in hooks
            ),
        )
    out += [
        f"The import’s hook “{old}” of “{agent}” is now “{new}”: the agent already has a hook with that id."
        for agent, old, new in m.hook_renames
    ]
    if has_hooks and m.renames:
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


def plan(name: str, target: MergeTarget, resolutions: dict) -> _Merge:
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
    )
    # The import as plain dicts shaped like the draft's, so the two can be combined directly.
    tree = imported.agents.model_dump(by_alias=True, exclude_none=True, mode="json")
    if target.mode == "merge":
        m.merge_root = tree["id"]
    m.renames = _renames(set(agents), tree, m.merge_root)
    _place(m, tree, parent)  # walks the whole imported tree
    return m
