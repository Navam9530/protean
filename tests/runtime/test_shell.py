"""Reading a hook command without running it: its syntax, and the programs it starts."""

import os
from pathlib import Path

import pytest

from protean.runtime import shell


@pytest.fixture
def tools(tmp_path: Path) -> Path:
    """A folder with one program in it, `mytool`, to be put on PATH."""
    folder = tmp_path / "tools"
    folder.mkdir()
    (folder / "mytool").write_text("#!/bin/sh\ntrue\n")
    (folder / "mytool").chmod(0o755)
    return folder


@pytest.fixture
def where(tmp_path: Path) -> Path:
    """The folder a hook runs in."""
    folder = tmp_path / "hook"
    folder.mkdir()
    return folder


def env_with(*folders: Path) -> dict[str, str]:
    return {"PATH": os.pathsep.join([*map(str, folders), "/usr/bin", "/bin"])}


def check(action: str, where: Path, env: dict[str, str] | None = None) -> str | None:
    return shell.check(action, where, env or env_with())


# ---- syntax ------------------------------------------------------------------------------------


def test_a_command_that_parses_is_fine(where: Path) -> None:
    assert check('date -u +%FT%TZ >> "${TMPDIR:-/tmp}/x.log"', where) is None


def test_a_syntax_error_is_reported_and_names_the_shell_that_found_it(
    where: Path,
) -> None:
    message = check("if [ -f x ]; then echo hi", where)
    assert message and message.startswith(
        f"Shell syntax error (checked with /bin/sh, which is {shell.shell_name()} here): "
    )


def test_a_syntax_error_wins_over_a_missing_program(where: Path) -> None:
    message = check("nope-tool; if", where)
    assert message and "syntax error" in message.lower() and "nope-tool" not in message


def test_nothing_is_run_not_even_what_a_substitution_or_a_redirect_would(
    where: Path,
) -> None:
    marker = where / "marker"
    assert (
        check(f"touch {marker}; echo $(touch {marker}) > {marker}.out", where) is None
    )
    assert not marker.exists() and not (where / "marker.out").exists()
    assert check(f"touch {marker}; if", where)  # a syntax error, and still nothing ran
    assert not marker.exists()


def test_a_nul_character_is_reported_not_raised(where: Path) -> None:
    assert check("echo \0", where) == "The command contains a NUL character."


# ---- the programs -------------------------------------------------------------------------------


def test_a_program_that_is_not_there(where: Path) -> None:
    assert (
        check("definitely-not-a-program --x", where)
        == "`definitely-not-a-program` was not found on PATH."
    )


def test_a_program_is_looked_up_on_the_path_it_is_given(
    where: Path, tools: Path
) -> None:
    assert check("mytool arg", where, env_with(tools)) is None
    assert check("mytool arg", where, env_with()) == "`mytool` was not found on PATH."


def test_every_missing_program_is_named(where: Path) -> None:
    message = check("x=1 nope-one | nope-two && echo ok", where)
    assert (
        message == "`nope-one` was not found on PATH; `nope-two` was not found on PATH."
    )


def test_programs_inside_pipelines_conditions_loops_and_substitutions_are_looked_up(
    where: Path,
) -> None:
    assert shell.programs("cd x && python3 y.py | tee z") == [
        "cd"
    ]  # stops after the cd
    assert shell.programs("cat f | nope-tool") == ["cat", "nope-tool"]
    assert shell.programs("if [ -f x ]; then echo hi; else ruff check; fi") == [
        "echo",
        "ruff",
    ]
    assert shell.programs("for f in a b; do nope-tool $f; done") == ["nope-tool"]
    assert shell.programs("echo $(nope-tool)") == ["echo", "nope-tool"]
    assert shell.programs("a && b || c; d") == ["a", "b", "c", "d"]
    assert shell.programs("FOO=1 BAR=2 node a.js") == ["node"]


def test_builtins_and_functions_the_string_defines_count_as_found(where: Path) -> None:
    assert check("cd /tmp && echo hi", where) is None
    assert check("greet() { echo hi; }; greet", where) is None


def test_a_wrapper_is_looked_up_and_what_it_runs_is_not(where: Path) -> None:
    assert check("env FOO=bar nope-tool", where) is None
    assert check("nohup nope-tool &", where) is None


@pytest.mark.parametrize(
    "action",
    ['"$PYTHON" run.py', "~/bin/tool --x", "./scripts/*.sh", "{a,b}"],
)
def test_a_program_that_an_expansion_or_a_pattern_builds_cannot_be_looked_up(
    action: str,
) -> None:
    assert shell.programs(action) == []


def test_only_the_program_an_expansion_builds_is_left_out_not_the_commands_inside_it() -> (
    None
):
    assert shell.programs("$(which nope) --x") == ["which"]


@pytest.mark.parametrize(
    "action",
    [
        "cd sub && nope-tool",
        "pushd sub; nope-tool",
        "source env.sh && nope-tool",
        ". env.sh && nope-tool",
        'eval "$SETUP"; nope-tool',
        "PATH=/x:$PATH nope-tool",
        "export PATH=$PWD/bin:$PATH && nope-tool",
    ],
)
def test_nothing_after_a_command_that_moves_or_changes_path_is_looked_up(
    action: str, where: Path
) -> None:
    assert "nope-tool" not in shell.programs(action)
    assert check(action, where) is None


def test_a_command_bashlex_cannot_read_is_not_looked_up_but_its_syntax_still_is(
    where: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot(_: str):
        raise NotImplementedError("something bashlex does not do")

    monkeypatch.setattr(shell.bashlex, "parse", cannot)
    assert check("nope-tool", where) is None
    assert check("if", where)


# ---- paths and line endings ------------------------------------------------------------------------------


def test_a_path_is_taken_from_the_folder_the_command_runs_in(where: Path) -> None:
    script = where / "run.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    assert check("./run.sh", where) is None
    assert (
        check("./absent.sh", where)
        == "`./absent.sh` does not exist in the folder the command runs in."
    )


def test_a_script_without_the_executable_bit_says_what_to_do(where: Path) -> None:
    (where / "run.sh").write_text("#!/bin/sh\n")  # an upload never sets the bit
    assert check("./run.sh", where) == (
        "`./run.sh` is not executable (uploads do not keep the executable bit): "
        "run it with `sh ./run.sh`."
    )


def test_a_windows_line_break_is_named_instead_of_a_program_that_is_not_found(
    where: Path,
) -> None:
    message = check("echo a\r\nnope-tool\r", where)
    assert message and "CRLF" in message and "`nope-tool`" in message


def test_an_absolute_path_that_is_not_there(where: Path) -> None:
    assert check("/no/such/program", where) == "`/no/such/program` does not exist."
