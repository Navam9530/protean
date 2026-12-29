"""The layers of the code and who may import whom, so the structure cannot drift.

    core          infrastructure and the person's profile, knows nothing about families
    chat          chats on disk, in one neutral format
    family        what a family is: model, folder layout, validation, values, this device's settings
    providers     the model providers: the user's keys and sign-ins, and the catalogue
    github        the GitHub API and the user's token
    runtime       running a family: what its agents run with, their environment, processes, hook
                  commands and MCP servers, signing in to them, and checking that they work
    modules       the HTTP features; each uses the layers below and never another module

`app` ties the modules together and may import anything; `config` is imported by everyone.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "src" / "protean"
BELOW = {
    "core": set(),
    "family": {"core"},
    "chat": {"core"},
    "providers": {"core", "chat"},
    "github": {"core"},
    "runtime": {"core", "chat", "family", "providers"},
    "modules": {"core", "chat", "family", "providers", "github", "runtime"},
}


def unit(path: Path) -> str:
    """The layer of a file, or for a feature module its own name ("modules.drafts")."""
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:2]) if parts[0] == "modules" else parts[0]


def imported(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        names = []
        if isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        for name in names:
            parts = name.split(".")
            if parts[0] == "protean" and len(parts) > 1:
                found.add(".".join(parts[1:3]) if parts[1] == "modules" else parts[1])
    return found


FILES = sorted(
    p
    for p in ROOT.rglob("*.py")
    if "web_dist" not in p.parts and unit(p) not in ("app", "config", "__init__")
)


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_a_file_imports_only_from_the_layers_below(path: Path) -> None:
    me = unit(path)
    layer = me.split(".")[0]
    allowed = BELOW[layer] | {me, "config"}
    stray = {i for i in imported(path) if i not in allowed and i != "app"}
    assert not stray, f"{path.relative_to(ROOT)} ({me}) must not import {sorted(stray)}"
    assert "app" not in imported(path), "only the entry point imports app"
