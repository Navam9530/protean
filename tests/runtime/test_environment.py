"""The environment a program started for a family gets."""

import os
import sys
from pathlib import Path

import pytest

from protean.runtime.environment import child_env


@pytest.fixture
def in_venv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Protean running from a virtualenv, which `uv run` has put first on PATH."""
    venv = tmp_path / "protean-venv"
    (venv / "bin").mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(venv / "bin"), "/usr/local/bin", "/usr/bin"])
    )
    return venv


def test_the_whole_environment_is_inherited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_SETTING_OF_THE_USER", "kept")
    assert child_env()["SOME_SETTING_OF_THE_USER"] == "kept"


def test_the_declared_values_are_added_and_win(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOKEN", "from the shell")
    env = child_env({"TOKEN": "declared", "OTHER": "new"})
    assert (env["TOKEN"], env["OTHER"]) == ("declared", "new")


def test_protean_s_own_virtualenv_comes_off_path(in_venv: Path) -> None:
    env = child_env()
    assert env["PATH"] == os.pathsep.join(["/usr/local/bin", "/usr/bin"])
    assert "VIRTUAL_ENV" not in env


def test_the_virtualenv_is_found_however_the_path_spells_it(
    in_venv: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    link = tmp_path / "link-to-venv"
    link.symlink_to(in_venv)
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", str(link / "bin") + "/"]))
    assert child_env()["PATH"] == "/usr/bin"


def test_empty_and_relative_path_entries_stay_as_the_user_wrote_them(
    in_venv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(in_venv / "bin"), "", "tools/bin", "/usr/bin"])
    )
    assert child_env()["PATH"] == os.pathsep.join(["", "tools/bin", "/usr/bin"])


def test_another_virtualenv_of_the_user_is_left_alone(
    in_venv: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    theirs = tmp_path / "their-venv"
    (theirs / "bin").mkdir(parents=True)
    monkeypatch.setenv("VIRTUAL_ENV", str(theirs))
    monkeypatch.setenv("PATH", os.pathsep.join([str(theirs / "bin"), "/usr/bin"]))
    env = child_env()
    assert env["VIRTUAL_ENV"] == str(theirs) and env["PATH"].startswith(
        str(theirs / "bin")
    )


def test_outside_a_virtualenv_the_path_is_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    monkeypatch.setenv("PATH", "/a/bin:/b/bin")
    assert child_env()["PATH"] == "/a/bin:/b/bin"
