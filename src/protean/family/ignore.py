"""Which files of a skill, MCP server or hook folder count.

A family's item folders are copied, counted, compared, published and exported without what their
own `.gitignore` files leave out, and always without the names in `config.IGNORED_NAMES`
(dependencies and caches: they are installed on the user's machine, never shipped). A `.gitignore`
works as in git: it applies to its own folder and below, a deeper one overrides a higher one, and
a folder that is left out is never entered. Only `.gitignore` files inside an item folder are
read. The family folder's own is not: it is not part of a family.

One walk (`_counted`) serves both a folder on disk and the paths a browser picked (`keep`), so the
UI and the server always leave out the same files.
"""

import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

from pathspec import GitIgnoreSpec

from protean import config

# A folder is a path relative to the root ("" is the root, "lib/util" a folder below it).
Listing = Callable[
    [str], tuple[list[str], list[str]]
]  # a folder -> (folders, other entries)
Read = Callable[
    [str], str | None
]  # a folder -> the text of its .gitignore, if it has one
Honor = Callable[[str], bool]  # whether the .gitignore of a folder is read

_ITEM_DEPTH = {
    "hooks": 3,
    "skills": 3,
    "mcps": 3,
}  # <kind>/<agent>/<item>: hooks/<agent>/<cwd>, skills/<agent>/<skill>, ...


def everywhere(folder: str) -> bool:
    """Every .gitignore counts: the root is itself an item folder."""
    return True


def inside_item(folder: str) -> bool:
    """Only a .gitignore at or below an item folder counts: the root is a whole family."""
    parts = folder.split("/")
    return len(parts) >= _ITEM_DEPTH.get(parts[0], len(parts) + 1)


def _spec(text: str) -> GitIgnoreSpec:
    """The rules of one .gitignore. Like git, it skips a line that is not a valid pattern."""
    lines = text.splitlines()
    try:
        return GitIgnoreSpec.from_lines(lines)
    except ValueError:
        good = []
        for line in lines:
            try:
                GitIgnoreSpec.from_lines([line])
            except ValueError:
                continue
            good.append(line)
        return GitIgnoreSpec.from_lines(good)


def _skipper(read: Read, honor: Honor) -> Callable[[str, str, bool], bool]:
    """`skipped(folder, name, is_dir)`: whether an entry of `folder` is left out."""
    chains: dict[str, tuple[tuple[str, GitIgnoreSpec], ...]] = {}

    def rules(folder: str) -> tuple[tuple[str, GitIgnoreSpec], ...]:
        """The .gitignore files that apply inside `folder`, outermost first, with their folders."""
        if folder not in chains:
            outer = rules(folder.rpartition("/")[0]) if folder else ()
            text = read(folder) if honor(folder) else None
            chains[folder] = outer if text is None else (*outer, (folder, _spec(text)))
        return chains[folder]

    def skipped(folder: str, name: str, is_dir: bool) -> bool:
        if name in config.IGNORED_NAMES:
            return True
        for base, spec in reversed(
            rules(folder)
        ):  # the deepest .gitignore that says anything wins
            path = f"{folder[len(base) :].lstrip('/')}/{name}".lstrip("/")
            hit = spec.check_file(f"{path}/" if is_dir else path).include
            if hit is not None:
                return hit
        return False

    return skipped


def _counted(listing: Listing, read: Read, honor: Honor) -> Iterator[str]:
    """The path of every entry that counts, relative to the root. Links count as entries."""
    skipped = _skipper(read, honor)
    stack = [""]
    while stack:
        folder = stack.pop()
        folders, others = listing(folder)
        prefix = f"{folder}/" if folder else ""
        yield from (prefix + n for n in others if not skipped(folder, n, False))
        stack += [prefix + n for n in folders if not skipped(folder, n, True)]


def _disk(root: Path) -> tuple[Listing, Read]:
    def listing(folder: str) -> tuple[list[str], list[str]]:
        folders: list[str] = []
        others: list[str] = []
        with os.scandir(root / folder) as entries:
            for entry in entries:
                (folders if entry.is_dir(follow_symlinks=False) else others).append(
                    entry.name
                )
        return folders, others

    def read(folder: str) -> str | None:
        try:
            return (root / folder / ".gitignore").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            return None

    return listing, read


def files(root: Path, honor: Honor = everywhere) -> list[Path]:
    """The entries under `root` that count, sorted: files and links (a link is for the caller to
    refuse or skip). Empty when `root` is not a folder."""
    if not root.is_dir():
        return []
    return [root / p for p in sorted(_counted(*_disk(root), honor))]


def everything(root: Path) -> list[Path]:
    """Every file under `root`, left out or not: what is really on disk."""
    return [p for p in sorted(root.rglob("*")) if p.is_file()]


def copy(src: Path, dst: Path) -> None:
    """Copy the folder `src` to `dst` without what is left out. Links stay links."""
    dst.mkdir(parents=True, exist_ok=True)
    for path in files(src):
        target = dst / path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target, follow_symlinks=False)


def keep(
    paths: list[str], texts: dict[str, str], honor: Honor = everywhere
) -> list[str]:
    """Of the relative `paths` of a picked folder, the ones that count. `texts` holds the
    .gitignore files among them, by path. The same walk as `files`, over a list instead of a disk."""
    folders: dict[str, set[str]] = {}
    others: dict[str, set[str]] = {}
    for path in paths:
        parts = path.split("/")
        for i in range(len(parts) - 1):
            folders.setdefault("/".join(parts[:i]), set()).add(parts[i])
        others.setdefault("/".join(parts[:-1]), set()).add(parts[-1])

    def listing(folder: str) -> tuple[list[str], list[str]]:
        return sorted(folders.get(folder, ())), sorted(others.get(folder, ()))

    def read(folder: str) -> str | None:
        return texts.get(f"{folder}/.gitignore" if folder else ".gitignore")

    counted = set(_counted(listing, read, honor))
    return [p for p in paths if p in counted]
