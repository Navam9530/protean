"""Saved families, in families/<name>/. Written only by saving a draft (families/save.py); here
they are listed, read and deleted. Editing one means making a draft copy of it."""

import shutil

from protean import config
from protean.core import profile
from protean.core.errors import NOT_FOUND, AppError
from protean.core.storage import read_json
from protean.family import published, values
from protean.family import settings as settings_store
from protean.family.folder import read_prompts
from protean.modules.families import editor
from protean.modules.families.cards import FamilyCard, card_fields
from protean.modules.families.schemas import FamilyOut
from protean.runtime import family_issues
from protean.runtime.mcp import oauth


def cards() -> list[FamilyCard]:
    out = []
    for folder in config.FAMILIES_DIR.iterdir():
        if folder.name.startswith(".") or not (folder / "family.json").is_file():
            continue  # a family that is being swapped in
        family = read_json(folder / "family.json") or {}
        modified = int((folder / "family.json").stat().st_mtime * 1000)
        out.append(
            FamilyCard(
                **card_fields("family", folder, family, modified),
                published_family_version=published.version(folder.name),
                listed=published.listed(folder.name),
                can_publish=profile.owns(folder.name.split("_")[0]),
            )
        )
    return sorted(out, key=lambda f: f.updated_at, reverse=True)


def read(name: str) -> FamilyOut:
    folder = config.FAMILIES_DIR / name
    family = read_json(folder / "family.json")
    if family is None:
        raise AppError(404, NOT_FOUND, f"There is no family named “{name}”.")
    return FamilyOut(
        name=name,
        family=family,
        prompts=read_prompts(folder),
        stored=values.stored("family", name),
        issues=family_issues.of("family", name),
        **editor.opened("family", name, family),
    )


def delete(name: str) -> None:
    """Delete the saved family from this machine. Fine when it is already gone. A draft of the
    same name is left alone (it becomes a family that has never been saved)."""
    shutil.rmtree(config.FAMILIES_DIR / name, ignore_errors=True)
    values.delete("family", name)
    settings_store.delete("family", name)
    oauth.forget("family", name)
    published.forget(name)
