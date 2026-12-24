"""Which of the files of a picked folder are worth uploading.

The UI asks before it uploads a folder, so it never sends an install or a cache: this applies the
same rules as everything else (`family.ignore`), so what it leaves out is what the server would
leave out.
"""

from pathlib import Path

from protean.family import ignore
from protean.family.validation.archive import target
from protean.modules.families.schemas import Kept, PickedFolder


def _relative(path: str) -> str | None:
    """The path without the picked folder's own name, or None for a file outside any folder.
    Refuses an unsafe path, as an upload does."""
    found = target(Path(), path)
    return None if found is None else found.as_posix()


def keep(picked: PickedFolder) -> Kept:
    pairs = [(p, _relative(p)) for p in picked.paths]
    texts = {
        rel: text
        for path, text in picked.gitignores.items()
        if (rel := _relative(path)) is not None
    }
    honor = ignore.everywhere if picked.kind == "item" else ignore.inside_item
    counted = set(
        ignore.keep([rel for _, rel in pairs if rel is not None], texts, honor)
    )
    return Kept(keep=[path for path, rel in pairs if rel in counted])
