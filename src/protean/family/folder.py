"""Family folders on disk. families/<name>/ and drafts/<name>/ share one layout:

    family.json
    prompts/<agent-id>.md
    skills/<agent-id>/<skill-id>/...
    mcps/<agent-id>/<cwd>/...           (the folder a harness-managed MCP server runs in, when it
                                         names one; any files, and several servers may share it)
    hooks/<agent-id>/<cwd>/...          (the folder a hook runs in, when it names one; likewise)
    LICENSE*, README*                   (kept as they are)

Only what family.json lists is kept, and inside the folders of skills, MCP servers and hooks only
what `ignore` lets count. Names are <owner>_<repo>. Only names made of these parts ever reach the
file system.
"""

import filecmp
import json
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

from protean import config
from protean.core.errors import INTERNAL, AppError
from protean.core.storage import read_json
from protean.family import ignore
from protean.family.schemas import Family, walk_agents

EXTRA_FILES = ("LICENSE", "LICENCE", "COPYING", "README")

Kind = Literal[
    "skills", "mcps", "hooks"
]  # what a folder under an agent holds: <kind>/<agent>/<item>/ (item: a skill's id, else a cwd)


def read_prompts(folder: Path) -> dict[str, str]:
    """Every prompts/<agent-id>.md in the folder, by agent id."""
    return {
        p.stem: p.read_text(encoding="utf-8", errors="replace")
        for p in sorted((folder / "prompts").glob("*.md"))
    }


def _compact(value: Any) -> Any:
    """Without what says nothing: a key that is None, [] or {} (an optional key is left out, not
    written empty). A string stays, even an empty one: a mandatory text that is blank is a mistake
    to be seen, not hidden."""
    if isinstance(value, dict):
        kept = {k: _compact(v) for k, v in value.items()}
        return {k: v for k, v in kept.items() if v is not None and v != [] and v != {}}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def family_json(family: Family) -> str:
    data = family.model_dump(by_alias=True, exclude_none=True, mode="json")
    return json.dumps(_compact(data), indent=2)


def agent_dicts(family: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every agent of a family given as a dict (a draft may be unfinished)."""
    stack = [family.get("agents")]
    while stack:
        agent = stack.pop()
        if isinstance(agent, dict):
            yield agent
            stack += agent.get("sub-agents") or []


def agent_ids(family: dict[str, Any]) -> list[str]:
    return [a["id"] for a in agent_dicts(family) if isinstance(a.get("id"), str)]


def family_names() -> list[str]:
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


def current(name: str) -> Literal["draft", "family"]:
    """Which copy of a family is the current one: its draft when there is one, else the saved
    family (which may not exist either). A name is taken once, so the two are one family."""
    if (config.DRAFTS_DIR / name / "family.json").is_file():
        return "draft"
    return "family"


def find_mcp(
    family: dict[str, Any], agent_id: str, mcp_id: str
) -> dict[str, Any] | None:
    """The family.json entry of an agent's MCP server, as it is written."""
    for agent in agent_dicts(family):
        if agent.get("id") == agent_id:
            for each in agent.get("mcps") or []:
                if isinstance(each, dict) and each.get("id") == mcp_id:
                    return each
    return None


def item_dirs(family: dict[str, Any]) -> list[Path]:
    """The folders, relative to the family folder, that family.json lists: a skill's, and the
    `cwd` of a harness-managed MCP server and of a hook (several may share one). `family` may be
    an unfinished draft, but must have passed the id checks."""
    dirs: list[Path] = []
    for agent in agent_dicts(family):
        agent_id = agent["id"]
        dirs += [
            Path("skills", agent_id, skill["id"]) for skill in agent.get("skills") or []
        ]
        dirs += [
            Path("mcps", agent_id, mcp["cwd"])
            for mcp in agent.get("mcps") or []
            if isinstance(mcp, dict)
            and mcp.get("managedBy") == "harness"
            and mcp.get("cwd")
        ]
        dirs += [
            Path("hooks", agent_id, hook["cwd"])
            for hook in agent.get("hooks") or []
            if isinstance(hook, dict) and hook.get("cwd")
        ]
    return list(dict.fromkeys(dirs))


def _entries(folder: Path, family: dict[str, Any], counted: bool) -> list[Path]:
    """What the listed item folders hold (`counted`: only what `ignore` lets count), and the
    LICENSE and README of the family."""
    entries: list[Path] = []
    for item in item_dirs(family):
        found = (
            ignore.files(folder / item) if counted else ignore.everything(folder / item)
        )
        entries += found
    if folder.is_dir():
        entries += [
            p
            for p in folder.iterdir()
            if p.is_file() and p.name.upper().startswith(EXTRA_FILES)
        ]
    return entries


def kept(folder: Path, family: dict[str, Any], counted: bool = True) -> list[Path]:
    """The files of skills, MCP servers and hook folders that save would keep, plus LICENSE and
    README: what the family lists. Folders that are not listed (removed items) stay on disk until
    save and do not count. With `counted=False` the files that `ignore` leaves out are in it
    too: what is really on disk. `family` must have passed the id checks."""
    return [p for p in _entries(folder, family, counted) if p.is_file()]


def shipped(folder: Path, family: dict[str, Any]) -> list[Path]:
    """Every file of a saved family, and so what publishing and exporting carry: family.json, the
    prompts of its agents, and what `kept` counts. A link is in it for the caller to refuse."""
    files = [
        folder / "family.json",
        *(folder / "prompts" / f"{agent['id']}.md" for agent in agent_dicts(family)),
        *_entries(folder, family, True),
    ]
    return [p for p in files if p.is_file() or p.is_symlink()]


def copy_family(src: Path, dst: Path, family: Family) -> None:
    """Copy what `family` lists, plus LICENSE and README, from `src` into the new folder `dst`.

    family.json is written from `family` itself (so the caller can set the name); anything in
    `src` that family.json does not list is left behind, and so is what `ignore` leaves out of a
    listed folder. Listed files that are missing are skipped: checking that they exist is the
    integrity check's job.
    """
    dst.mkdir(parents=True)
    (dst / "family.json").write_text(family_json(family), encoding="utf-8")
    for agent in walk_agents(family.agents):
        prompt = src / "prompts" / f"{agent.id}.md"
        if prompt.is_file():
            (dst / "prompts").mkdir(exist_ok=True)
            shutil.copy2(prompt, dst / "prompts" / prompt.name)
    data = family.model_dump(by_alias=True, exclude_none=True, mode="json")
    for item in item_dirs(data):
        if (src / item).is_dir():
            ignore.copy(src / item, dst / item)
    for entry in src.iterdir():
        if entry.is_file() and entry.name.upper().startswith(EXTRA_FILES):
            shutil.copy2(entry, dst / entry.name)


def build_folder(final: Path, fill) -> None:
    """Create `final` by filling a hidden temp folder and renaming it, so it is never half-made."""
    tmp = final.parent / f".{final.name}.{uuid.uuid4().hex}"
    try:
        fill(tmp)
        tmp.rename(final)
    except BaseException as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        if isinstance(exc, OSError):  # full disk, permissions, ...
            reason = exc.strerror or type(exc).__name__
            raise AppError(
                500, INTERNAL, f"Could not write the family folder: {reason}."
            ) from exc
        raise


def _files(folder: Path) -> list[Path]:
    family = read_json(folder / "family.json") or {}
    return sorted(p.relative_to(folder) for p in shipped(folder, family))


def differs(new: Path, old: Path) -> bool:
    """Whether two family folders differ in any file that belongs to the family: what is left
    out (installs, caches, anything unlisted) does not count. family.json is compared without its
    version, because a changed version is the result of a save, not an edit."""
    names = _files(new)
    if names != _files(old):
        return True
    for name in names:
        if name.as_posix() == "family.json":
            a, b = (json.loads((f / name).read_text("utf-8")) for f in (new, old))
            a.pop("familyVersion", None)
            b.pop("familyVersion", None)
            if a != b:
                return True
        elif not filecmp.cmp(new / name, old / name, shallow=False):
            return True
    return False


def replace_folder(final: Path, new: Path) -> None:
    """Put the finished folder `new` in place of `final`, so `final` is never half-written:
    the old one is moved aside first and put back if the swap fails."""
    aside = final.parent / f".{final.name}.old.{uuid.uuid4().hex}"
    if final.exists():
        final.rename(aside)
    try:
        new.rename(final)
    except BaseException:
        if aside.exists():
            aside.rename(final)
        raise
    shutil.rmtree(aside, ignore_errors=True)
