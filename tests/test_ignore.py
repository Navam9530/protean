"""Which files of an item folder count: its .gitignore files and the built-in names."""

from pathlib import Path

import pytest

from protean.family import ignore


def tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def counted(root: Path, **kw) -> list[str]:
    return [p.relative_to(root).as_posix() for p in ignore.files(root, **kw)]


def test_the_built_in_names_are_left_out_at_any_depth_without_a_gitignore(
    tmp_path,
) -> None:
    tree(
        tmp_path,
        {
            "run.py": "",
            "node_modules/a.js": "",
            "sub/__pycache__/x.pyc": "",
            "sub/.venv/bin/python": "",
            "sub/.git/config": "",
            ".DS_Store": "",
            "sub/keep.txt": "",
        },
    )
    assert counted(tmp_path) == ["run.py", "sub/keep.txt"]


def test_a_gitignore_leaves_out_what_it_lists(tmp_path) -> None:
    tree(
        tmp_path,
        {
            ".gitignore": "*.log\nbuild/\n/top.txt\n",
            "a.log": "",
            "x/b.log": "",
            "build/c.txt": "",
            "x/build/d.txt": "",
            "top.txt": "",
            "x/top.txt": "",
            "keep.txt": "",
        },
    )
    assert counted(tmp_path) == [".gitignore", "keep.txt", "x/top.txt"]


def test_a_directory_pattern_does_not_match_a_file_of_that_name(tmp_path) -> None:
    tree(tmp_path, {".gitignore": "build/\n", "build": "a file", "x/build/y": ""})
    assert counted(tmp_path) == [".gitignore", "build"]


def test_a_negation_brings_a_file_back(tmp_path) -> None:
    tree(
        tmp_path,
        {".gitignore": "*.log\n!keep.log\n", "a.log": "", "keep.log": ""},
    )
    assert counted(tmp_path) == [".gitignore", "keep.log"]


def test_a_deeper_gitignore_overrides_a_higher_one(tmp_path) -> None:
    tree(
        tmp_path,
        {
            ".gitignore": "*.log\n",
            "sub/.gitignore": "!*.log\n*.tmp\n",
            "a.log": "",
            "a.tmp": "",
            "sub/a.log": "",
            "sub/a.tmp": "",
        },
    )
    assert counted(tmp_path) == [".gitignore", "a.tmp", "sub/.gitignore", "sub/a.log"]


def test_a_gitignore_applies_only_in_its_own_folder_and_below(tmp_path) -> None:
    tree(
        tmp_path,
        {
            "sub/.gitignore": "x.txt\n",
            "sub/x.txt": "",
            "sub/deeper/x.txt": "",
            "x.txt": "",
            "other/x.txt": "",
        },
    )
    assert counted(tmp_path) == ["other/x.txt", "sub/.gitignore", "x.txt"]


def test_a_folder_that_is_left_out_is_not_entered(tmp_path) -> None:
    tree(
        tmp_path,
        {
            ".gitignore": "vendor/\n",
            "vendor/.gitignore": "!keep.txt\n",
            "vendor/keep.txt": "",
        },
    )
    assert counted(tmp_path) == [".gitignore"]


def test_the_built_in_names_cannot_be_brought_back(tmp_path) -> None:
    tree(tmp_path, {".gitignore": "!node_modules\n", "node_modules/a.js": ""})
    assert counted(tmp_path) == [".gitignore"]


def test_a_line_that_is_not_a_pattern_is_skipped_like_git_does(tmp_path) -> None:
    tree(tmp_path, {".gitignore": "!\n*.log\n", "a.log": "", "b.txt": ""})
    assert counted(tmp_path) == [".gitignore", "b.txt"]


def test_honor_decides_which_gitignore_files_are_read(tmp_path) -> None:
    tree(
        tmp_path,
        {
            ".gitignore": "*.txt\n",
            "a.txt": "",
            "sub/.gitignore": "*.md\n",
            "sub/b.md": "",
            "sub/b.txt": "",
        },
    )
    assert counted(tmp_path, honor=lambda folder: folder != "") == [
        ".gitignore",
        "a.txt",
        "sub/.gitignore",
        "sub/b.txt",
    ]


@pytest.mark.parametrize(
    ("folder", "reads"),
    [
        ("", False),
        ("hooks", False),
        ("hooks/lead", False),
        ("hooks/lead/notify", True),
        ("hooks/lead/notify/lib", True),
        ("skills", False),
        ("skills/lead", False),
        ("skills/lead/summarize", True),
        ("mcps/lead/github/src", True),
        ("prompts", False),
        ("other/deep/er", False),
    ],
)
def test_only_a_gitignore_inside_an_item_folder_counts_in_a_family(
    folder, reads
) -> None:
    assert ignore.inside_item(folder) is reads


def test_links_count_as_entries_and_a_missing_folder_is_empty(tmp_path) -> None:
    tree(tmp_path, {"run.py": ""})
    (tmp_path / "link").symlink_to("run.py")
    (tmp_path / "dirlink").symlink_to(".")
    assert counted(tmp_path) == ["dirlink", "link", "run.py"]
    assert ignore.files(tmp_path / "nope") == []


def test_everything_lists_what_is_on_disk(tmp_path) -> None:
    tree(tmp_path, {"run.py": "", "node_modules/a.js": ""})
    names = [p.relative_to(tmp_path).as_posix() for p in ignore.everything(tmp_path)]
    assert names == ["node_modules/a.js", "run.py"]


def test_copy_takes_only_what_counts_and_keeps_links(tmp_path) -> None:
    src = tree(
        tmp_path / "src",
        {
            ".gitignore": "*.log\n",
            "run.py": "x",
            "a.log": "",
            "node_modules/a.js": "",
            "sub/b.py": "y",
        },
    )
    (src / "link").symlink_to("run.py")
    dst = tmp_path / "dst"
    ignore.copy(src, dst)
    assert counted(dst) == [".gitignore", "link", "run.py", "sub/b.py"]
    assert (dst / "link").is_symlink() and (dst / "run.py").read_text() == "x"
    assert not (dst / "node_modules").exists()


def test_copying_a_folder_with_nothing_that_counts_still_makes_the_folder(
    tmp_path,
) -> None:
    src = tree(tmp_path / "src", {"node_modules/a.js": ""})
    ignore.copy(src, tmp_path / "dst")
    assert (tmp_path / "dst").is_dir() and counted(tmp_path / "dst") == []


# ---- the same files for a folder on disk and for the paths a browser picked ---------------------

RICH = {
    ".gitignore": "*.log\n/docs/\n",
    "run.py": "",
    "a.log": "",
    "docs/readme.md": "",
    "lib/.gitignore": "*.tmp\n!keep.log\n",
    "lib/x.tmp": "",
    "lib/keep.log": "",
    "lib/deeper/.gitignore": "secret.txt\n",
    "lib/deeper/secret.txt": "",
    "lib/deeper/ok.txt": "",
    "node_modules/pkg/index.js": "",
    "lib/node_modules/p.js": "",
    "__pycache__/m.pyc": "",
    "vendor/.gitignore": "!k\n",
    "vendor/k": "",
    ".DS_Store": "",
}


@pytest.mark.parametrize("honor", [ignore.everywhere, ignore.inside_item])
def test_keep_agrees_with_files_on_the_same_tree(tmp_path, honor) -> None:
    files = {
        **RICH,
        "hooks/lead/n/.gitignore": "*.out\n",
        "hooks/lead/n/a.out": "",
        "hooks/lead/n/a.py": "",
    }
    files |= {"hooks/.gitignore": "*.py\n", "skills/s/.gitignore": "x\n"}
    tree(tmp_path, files)
    paths = sorted(
        p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
    )
    texts = {p: (tmp_path / p).read_text() for p in paths if p.endswith(".gitignore")}
    on_disk = counted(tmp_path, honor=honor)
    picked = ignore.keep(paths, texts, honor)
    assert picked == on_disk
    assert on_disk  # the comparison is not between two empty lists


def test_keep_keeps_the_order_it_was_given(tmp_path) -> None:
    paths = ["b.txt", "node_modules/x.js", "a.txt", ".gitignore", "c.log"]
    assert ignore.keep(paths, {".gitignore": "*.log\n"}) == [
        "b.txt",
        "a.txt",
        ".gitignore",
    ]
