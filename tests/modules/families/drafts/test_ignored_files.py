"""What a hook folder leaves out (installs, caches, what its .gitignore lists), everywhere files
are counted, copied, compared, published or exported."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from helpers import family, good_files, make_import, parse_events

from protean import config
from protean.core import profile
from protean.core.errors import AppError
from protean.family.schemas import read_family
from protean.modules.publish import preflight

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
HOOK = {
    "id": "notify",
    "event": "turnEnd",
    "action": "python3 run.py",
    "cwd": "notify",
}


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def saved(client, home) -> Path:
    """A saved family with one hook folder that has a .gitignore."""
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    doc = client.get(SHOWN).json()
    doc["family"]["agents"]["hooks"] = [HOOK]
    doc["prompts"] = {"root": "You lead."}
    assert client.put(URL, json=doc).status_code == 200
    parts = [
        ("files", ("notify/run.py", b"print(1)")),
        ("files", ("notify/.gitignore", b"*.log\n")),
    ]
    assert client.put(f"{URL}/agents/root/hooks/notify", files=parts).status_code == 200
    assert save(client)[-1][0] == "done"
    return home / "families" / NAME


def save(client) -> list:
    return parse_events(client.post(f"{URL}/save", json={}).text)


def install(folder: Path) -> None:
    """What running a hook leaves behind: an install, a cache, and a log its .gitignore lists."""
    for rel in ("node_modules/pkg/index.js", "__pycache__/run.pyc", "debug.log"):
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 100)


def family_with_hook(**changes) -> dict:
    """The helper family, its root agent (`lead`) with the hook."""
    fam = family(**changes)
    agents = fam["agents"]
    agents["hooks"] = [HOOK]
    return fam


def size(client) -> int:
    return client.get("/api/families").json()["families"][0]["size"]


def names(folder: Path) -> list[str]:
    return sorted(
        p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()
    )


# ---- sizes and limits -----------------------------------------------------------------------


def test_the_card_counts_everything_on_disk(client, saved) -> None:
    before = size(client)
    install(saved / "hooks" / "root" / "notify")
    assert size(client) == before + 300


def test_the_limits_do_not_count_what_is_left_out(
    client, home, saved, monkeypatch
) -> None:
    monkeypatch.setattr(
        config, "MAX_FILES", 5
    )  # family.json, a prompt and two files: 4
    assert (
        client.post("/api/drafts", json={"kind": "family", "name": NAME}).status_code
        == 201
    )
    base = home / "drafts" / NAME / "hooks" / "root" / "notify"
    install(base)  # three more files on disk, none of them counted
    doc = client.get(SHOWN).json()
    assert client.put(URL, json=doc).status_code == 200
    parts = [("files", ("notify/run.py", b"print(2)"))]
    assert client.put(f"{URL}/agents/root/hooks/notify", files=parts).status_code == 200
    for n in ("a", "b", "c"):  # three that do count: past the limit
        (base / f"{n}.txt").write_text(n)
    r = client.put(URL, json=doc)
    assert r.status_code == 413 and r.json()["error"]["code"] == "too_large"


def test_an_upload_skips_what_is_left_out_and_does_not_count_it(
    client, home, saved, monkeypatch
) -> None:
    monkeypatch.setattr(config, "MAX_FILES", 5)
    client.post("/api/drafts", json={"kind": "family", "name": NAME})
    files = {
        "run.py": "x",
        ".gitignore": "*.log\n",
        "a.log": "x",
        **{f"node_modules/p{i}.js": "x" for i in range(30)},
        ".git/config": "x",
    }
    parts = [("files", (f"notify/{p}", t.encode())) for p, t in files.items()]
    r = client.put(f"{URL}/agents/root/hooks/notify", files=parts)
    assert r.status_code == 200 and r.json()["files"] == 2
    assert names(home / "drafts" / NAME / "hooks" / "root" / "notify") == [
        ".gitignore",
        "run.py",
    ]


# ---- copying and saving ---------------------------------------------------------------------


def test_copying_a_family_to_a_draft_leaves_out_what_its_folders_leave_out(
    client, home, saved
) -> None:
    install(saved / "hooks" / "root" / "notify")
    client.post("/api/drafts", json={"kind": "family", "name": NAME})
    assert names(home / "drafts" / NAME / "hooks" / "root" / "notify") == [
        ".gitignore",
        "run.py",
    ]
    assert (
        saved / "hooks" / "root" / "notify" / "node_modules"
    ).is_dir()  # the family is untouched


def test_saving_a_draft_that_changed_nothing_is_no_change_despite_an_install(
    client, home, saved
) -> None:
    install(saved / "hooks" / "root" / "notify")
    client.post("/api/drafts", json={"kind": "family", "name": NAME})
    events = save(client)
    assert events[-1][0] == "done"
    assert events[-1][1]["changed"] is False
    assert events[-1][1]["familyVersion"] == "0.1.0"
    assert (
        saved / "hooks" / "root" / "notify" / "node_modules"
    ).is_dir()  # not replaced


def test_a_real_change_is_still_a_change_with_an_install_present(
    client, home, saved
) -> None:
    install(saved / "hooks" / "root" / "notify")
    client.post("/api/drafts", json={"kind": "family", "name": NAME})
    parts = [("files", ("notify/run.py", b"print(2)"))]
    client.put(f"{URL}/agents/root/hooks/notify", files=parts)
    events = save(client)
    assert (
        events[-1][1]["changed"] is True and events[-1][1]["familyVersion"] == "0.1.1"
    )


# ---- publishing and exporting ---------------------------------------------------------------


def test_publish_carries_only_what_family_json_lists(client, home, saved) -> None:
    install(saved / "hooks" / "root" / "notify")
    (saved / "stray").mkdir()
    (saved / "stray" / "x.txt").write_text("x")
    (saved / "hooks" / "root" / "unlisted").mkdir()
    (saved / "hooks" / "root" / "unlisted" / "y.txt").write_text("y")
    files = preflight.family_files(saved, read_family(saved))
    assert [p.relative_to(saved).as_posix() for p in files] == [
        "family.json",
        "hooks/root/notify/.gitignore",
        "hooks/root/notify/run.py",
        "prompts/root.md",
    ]


def test_publish_refuses_a_link_but_not_one_inside_an_install(client, saved) -> None:
    folder = saved / "hooks" / "root" / "notify"
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "bin").symlink_to("../run.py")
    assert preflight.family_files(saved, read_family(saved))  # fine: it is left out
    (folder / "link").symlink_to("run.py")
    with pytest.raises(AppError, match="is a link"):
        preflight.family_files(saved, read_family(saved))


def test_an_export_carries_the_same_files(client, saved) -> None:
    install(saved / "hooks" / "root" / "notify")
    (saved / "stray").mkdir()
    (saved / "stray" / "x.txt").write_text("x")
    r = client.get(f"/api/families/{NAME}/export")
    got = sorted(zipfile.ZipFile(io.BytesIO(r.content)).namelist())
    assert got == [
        f"{NAME}/family.json",
        f"{NAME}/hooks/root/notify/.gitignore",
        f"{NAME}/hooks/root/notify/run.py",
        f"{NAME}/prompts/root.md",
    ]


# ---- imports --------------------------------------------------------------------------------


def upload(client, files: dict, top="code-crew"):
    parts = [("files", (f"{top}/{p}", t.encode())) for p, t in files.items()]
    r = client.post("/api/imports/upload", files=parts)
    assert r.status_code == 200, r.text
    return parse_events(r.text)


def test_an_uploaded_family_folder_reads_gitignore_files_only_inside_item_folders(
    client, home
) -> None:
    files = good_files(
        **{
            "family.json": json.dumps(family_with_hook()),
            ".gitignore": "*.md\n",  # the family's own: not read
            "hooks/lead/notify/.gitignore": "*.log\n",
            "hooks/lead/notify/run.py": "x",
            "hooks/lead/notify/notes.md": "kept",
            "hooks/lead/notify/a.log": "x",
            "hooks/lead/notify/node_modules/p.js": "x",
        }
    )
    events = upload(client, files)
    body = events[-1][1]
    assert events[-1][0] == "done"
    imported = home / "imports" / body["importId"]
    assert names(imported / "hooks" / "lead" / "notify") == [
        ".gitignore",
        "notes.md",
        "run.py",
    ]
    assert (imported / "README.md").is_file()  # a root .md file was not ignored


def test_merging_an_import_copies_what_counts_only(client, home) -> None:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    root = {
        "id": "helper",
        "name": "helper",
        "description": "Coordinates the family and delegates work to sub-agents.",
        "mcps": [],
        "skills": [],
        "hooks": [HOOK],
        "sub-agents": [],
    }
    make_import(
        home,
        {
            "family.json": json.dumps(family(agents=root)),
            "prompts/helper.md": "You help.",
            "hooks/helper/notify/run.py": "x",
            "hooks/helper/notify/node_modules/a.js": "y",
            "hooks/helper/notify/__pycache__/run.pyc": "z",
        },
    )
    body = {"importId": "a" * 32, "parentId": "root", "mode": "append"}
    assert client.post(f"{URL}/merge", json=body).status_code == 200
    assert names(home / "drafts" / NAME / "hooks" / "helper" / "notify") == ["run.py"]
