"""Drafts: families being built, in drafts/<name>/. Autosaved, possibly incomplete, never deleted
automatically. Everything here is synchronous with no awaits, so on the event loop each call runs
to completion before the next starts and needs no locks."""

import shutil
from pathlib import Path

from protean import config
from protean.core import profile
from protean.core.errors import ALREADY_EXISTS, CONFLICT, NOT_FOUND, AppError
from protean.core.storage import read_json, write_json_atomic, write_text_atomic
from protean.family import prompt_sections, values
from protean.family import settings as settings_store
from protean.family.folder import (
    agent_ids,
    build_folder,
    copy_family,
    family_json,
    read_prompts,
)
from protean.family.schemas import Agent, Family, read_family
from protean.family.validation import safety
from protean.modules.families import editor
from protean.modules.families.cards import CardFields, card_fields
from protean.modules.families.schemas import (
    Blank,
    DraftDoc,
    DraftEdit,
    DraftSource,
    FamilyOut,
    FromFamily,
    FromImport,
    PromptSections,
    PromptSectionsRequest,
    Saved,
)
from protean.runtime import family_issues
from protean.runtime.mcp import oauth


def _folder(name: str) -> Path:
    return config.DRAFTS_DIR / name


def _updated_at(folder: Path) -> int:
    """When the draft document last changed: its newest file (family.json or a prompt)."""
    files = [
        folder / "family.json",
        *(folder / "prompts").glob("*.md"),
        *settings_store.folder("draft", folder.name).glob("*.json"),
    ]
    newest = max(p.stat().st_mtime_ns for p in files)
    return newest // 1_000_000


def _ensure_free(name: str) -> None:
    if _folder(name).exists() or (config.FAMILIES_DIR / name).exists():
        raise AppError(
            409, ALREADY_EXISTS, f"A family or draft named “{name}” already exists."
        )


def _blank() -> Family:
    return Family(
        schema_url=config.SCHEMA_URL,
        schema_version=config.SCHEMA_VERSION,
        family_version=config.NEW_FAMILY_VERSION,
        agents=Agent.model_validate(config.ROOT_AGENT),
    )


def _write_blank(folder: Path, family: Family) -> None:
    folder.mkdir()
    (folder / "family.json").write_text(family_json(family), encoding="utf-8")


def cards() -> list[CardFields]:
    out = []
    for folder in config.DRAFTS_DIR.iterdir():
        if folder.name.startswith(".") or not (folder / "family.json").is_file():
            continue  # a draft that is still being built
        family = read_json(folder / "family.json") or {}
        out.append(
            CardFields(**card_fields("draft", folder, family, _updated_at(folder)))
        )
    return sorted(out, key=lambda d: d.updated_at, reverse=True)


def read(name: str) -> FamilyOut:
    folder = _folder(name)
    family = read_json(folder / "family.json")
    if family is None:
        raise AppError(404, NOT_FOUND, f"There is no draft named “{name}”.")
    return FamilyOut(
        name=name,
        family=family,
        prompts=read_prompts(folder),
        stored=values.stored("draft", name),
        updated_at=_updated_at(folder),
        issues=family_issues.of("draft", name),
        default_bump=config.DEFAULT_BUMP
        if (config.FAMILIES_DIR / name).is_dir()
        else None,
        **editor.opened("draft", name, family),
    )


def blocks(name: str, request: PromptSectionsRequest) -> PromptSections:
    """The tools block, and the skills block of each agent asked about, read from the draft's
    SKILL.md files."""
    folder = _folder(name)
    if not (folder / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no draft named “{name}”.")
    return PromptSections(
        tools=prompt_sections.tools_block(),
        skills={
            agent_id: prompt_sections.skills_block(folder, agent_id, skill_ids)
            for agent_id, skill_ids in request.skills.items()
        },
    )


def _forget_values(name: str) -> None:
    """A new family starts without values or settings: any left under its name are from an
    earlier one."""
    values.delete("draft", name)
    values.delete("family", name)
    settings_store.delete("draft", name)
    settings_store.delete("family", name)
    oauth.forget("draft", name)
    oauth.forget("family", name)


def create(source: DraftSource) -> tuple[FamilyOut, bool]:
    """Returns the draft and whether it was made now (False: an edit copy already existed)."""
    match source:
        case Blank():
            name = f"{profile.get().owner}_{source.repo}"
            _ensure_free(name)
            _forget_values(name)
            family = _blank()
            build_folder(_folder(name), lambda tmp: _write_blank(tmp, family))
        case FromFamily():
            name = source.name
            saved = config.FAMILIES_DIR / name
            if not (saved / "family.json").is_file():
                raise AppError(404, NOT_FOUND, f"There is no family named “{name}”.")
            if _folder(name).exists():
                return read(name), False  # keep working on the existing edit
            family = read_family(saved)
            build_folder(_folder(name), lambda tmp: copy_family(saved, tmp, family))
            values.fork(name)
            settings_store.fork(name)
            oauth.forget("draft", name)
        case FromImport():
            name = f"{source.owner}_{source.repo}"
            imported = config.IMPORTS_DIR / source.import_id
            if not (imported / "family.json").is_file():
                raise AppError(404, NOT_FOUND, "That import is no longer available.")
            _ensure_free(name)
            _forget_values(name)
            # The name comes from the repo, never from the file: the file's name is replaced.
            family = read_family(imported)
            build_folder(_folder(name), lambda tmp: copy_family(imported, tmp, family))
            shutil.rmtree(imported, ignore_errors=True)
    make_settings(name)
    return read(name), True


def make_settings(name: str, sent: dict | None = None) -> None:
    """Every agent of the draft has its settings file; those of agents that are gone are removed."""
    family = read_json(_folder(name) / "family.json") or {}
    settings_store.write("draft", name, agent_ids(family), sent)


def write(name: str, doc: DraftEdit) -> Saved:
    """Autosave: replace family.json and the prompts, writing only what changed.

    Skills and MCP folders are left alone: they come in through their own uploads.
    """
    folder = _folder(name)
    if not (folder / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no draft named “{name}”.")
    if doc.base_updated_at is not None and doc.base_updated_at != _updated_at(folder):
        raise AppError(
            409, CONFLICT, "This draft was changed elsewhere. Reload it to continue."
        )
    safety.check_draft(folder, doc.family, doc.prompts)
    write_files(folder, doc)
    make_settings(name, doc.settings)
    if doc.moves:
        values.move("draft", name, doc.moves)
        oauth.forget("draft", name)  # what is in memory is under the old ids
    # Values follow the names family.json lists, whether or not the editor sent any: a name that
    # is gone loses its value, one the editor did not send keeps it.
    values.write("draft", name, doc.family, doc.secrets or values.Secrets())
    oauth.prune(
        "draft", name, doc.family
    )  # a sign-in no entry can use any more is removed
    return Saved(
        updated_at=_updated_at(folder),
        issues=family_issues.of("draft", name),
        agents=editor.runtime("draft", name, doc.family)["agents"],
        sign_in=oauth.statuses("draft", name, doc.family),
    )


def write_files(folder: Path, doc: DraftDoc) -> int:
    """Write the document into the draft folder, only what changed. Checks nothing: the caller
    has already checked it (autosave in `write`, a merge on its own)."""
    prompts_dir = folder / "prompts"
    for agent_id, text in doc.prompts.items():
        path = prompts_dir / f"{agent_id}.md"
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            write_text_atomic(path, text)
    for old in prompts_dir.glob("*.md") if prompts_dir.is_dir() else []:
        if old.stem not in doc.prompts:
            old.unlink()
    if read_json(folder / "family.json") != doc.family:
        write_json_atomic(folder / "family.json", doc.family)
    return _updated_at(folder)


def discard(name: str) -> None:
    """Delete a draft. Fine when it is already gone. A saved family of the same name is
    untouched."""
    shutil.rmtree(_folder(name), ignore_errors=True)
    values.delete("draft", name)
    settings_store.delete("draft", name)
    oauth.forget("draft", name)
