import io

import pytest

from protean.family.validation import archive

URL = "/api/picks/filter"


def ask(client, kind, paths, gitignores=None):
    body = {"kind": kind, "paths": paths, "gitignores": gitignores or {}}
    return client.post(URL, json=body)


def test_a_picked_item_folder_keeps_what_counts(client) -> None:
    paths = [
        "notify/run.py",
        "notify/.gitignore",
        "notify/debug.log",
        "notify/node_modules/a.js",
        "notify/sub/x.py",
        "notify/.git/config",
    ]
    r = ask(client, "item", paths, {"notify/.gitignore": "*.log\n"})
    assert r.status_code == 200
    assert r.json() == {
        "keep": ["notify/run.py", "notify/.gitignore", "notify/sub/x.py"]
    }


def test_a_picked_family_folder_reads_only_gitignore_files_inside_item_folders(
    client,
) -> None:
    paths = [
        "fam/.gitignore",
        "fam/family.json",
        "fam/notes.txt",
        "fam/hooks/lead/n/.gitignore",
        "fam/hooks/lead/n/a.log",
        "fam/hooks/lead/n/run.py",
        "fam/hooks/lead/n/node_modules/x.js",
    ]
    gitignores = {"fam/.gitignore": "*.txt\n", "fam/hooks/lead/n/.gitignore": "*.log\n"}
    r = ask(client, "family", paths, gitignores)
    assert r.json()["keep"] == [
        "fam/.gitignore",
        "fam/family.json",
        "fam/notes.txt",  # the family's own .gitignore is not read
        "fam/hooks/lead/n/.gitignore",
        "fam/hooks/lead/n/run.py",
    ]


def test_it_answers_with_what_an_upload_would_store(client, tmp_path) -> None:
    files = {
        "hook/run.py": "x",
        "hook/.gitignore": "build/\n*.tmp\n!keep.tmp\n",
        "hook/build/out.bin": "x",
        "hook/a.tmp": "x",
        "hook/keep.tmp": "x",
        "hook/lib/node_modules/p.js": "x",
        "hook/lib/util.py": "x",
    }
    kept = ask(
        client, "item", list(files), {"hook/.gitignore": files["hook/.gitignore"]}
    )
    uploaded: list = [(n, io.BytesIO(t.encode())) for n, t in files.items()]
    archive.store_files(tmp_path, uploaded)
    stored = sorted(
        f"hook/{p.relative_to(tmp_path).as_posix()}"
        for p in tmp_path.rglob("*")
        if p.is_file()
    )
    assert sorted(kept.json()["keep"]) == stored
    assert stored  # not two empty lists


def test_a_file_outside_any_folder_is_not_kept(client) -> None:
    assert ask(client, "item", ["loose.txt", "d/a.txt"]).json() == {"keep": ["d/a.txt"]}


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "item", "paths": ["x/../../etc/passwd"]},
        {"kind": "item", "paths": ["/abs/file"]},
        {"kind": "item", "paths": ["d/x\\y"]},
        {"kind": "item", "paths": ["d/a"], "gitignores": {"d/../.gitignore": "x"}},
        {"kind": "other", "paths": []},
        {"paths": []},
    ],
)
def test_a_bad_request_is_refused(client, body) -> None:
    assert client.post(URL, json=body).status_code == 422
