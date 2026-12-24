"""Saved families, in families/<name>/. Written only by saving a draft (drafts/save.py); here
they are listed, read and deleted. Editing one means making a draft copy of it."""

import shutil

from protean import config
from protean.configuration import issues as configuration_issues
from protean.configuration import store as configuration_store
from protean.core.errors import NOT_FOUND, AppError
from protean.core.storage import read_json
from protean.family import published, values
from protean.family.card import card_fields
from protean.family.folder import read_prompts
from protean.family.validation.collect import collect
from protean.modules.families.schemas import FamilyOut, FamilySummary
from protean.runtime import oauth


def list_families() -> list[FamilySummary]:
    out = []
    for folder in config.FAMILIES_DIR.iterdir():
        if folder.name.startswith(".") or not (folder / "family.json").is_file():
            continue  # a family that is being swapped in
        family = read_json(folder / "family.json") or {}
        out.append(
            FamilySummary(
                **card_fields(
                    folder, family, int((folder / "family.json").stat().st_mtime * 1000)
                ),
                published_family_version=published.version(folder.name),
                listed=published.listed(folder.name),
            )
        )
    return sorted(out, key=lambda f: f.updated_at, reverse=True)


def read(name: str) -> FamilyOut:
    folder = config.FAMILIES_DIR / name
    family = read_json(folder / "family.json")
    if family is None:
        raise AppError(404, NOT_FOUND, f"There is no family named “{name}”.")
    prompts = read_prompts(folder)
    return FamilyOut(
        name=name,
        family=family,
        prompts=prompts,
        stored=values.stored("family", name),
        issues=[
            *collect(folder, family, prompts, "family", name),
            *configuration_issues.collect(name, family),
        ],
    )


def delete(name: str) -> None:
    """Delete the saved family from this machine. Fine when it is already gone. A draft of the
    same name is left alone (it becomes a family that has never been saved), and so is its
    configuration folder: a draft of the same name still uses it."""
    shutil.rmtree(config.FAMILIES_DIR / name, ignore_errors=True)
    values.delete("family", name)
    oauth.forget("family", name)
    published.forget(name)
    if not (config.DRAFTS_DIR / name).is_dir():
        configuration_store.delete_family(name)
