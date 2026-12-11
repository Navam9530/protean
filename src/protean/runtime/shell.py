"""Reading the command of a hook, or the command of an MCP server, without running anything.

`sh -n` only reads a command and `command -v` only looks a name up, so nothing here starts the
family's code. The shell is /bin/sh, the one that will run the command (a hook's `action` is run
with `sh -c`), so what it says is what the hook gets on this machine. Its name is in the message:
/bin/sh is bash on Fedora and dash on Debian and Ubuntu, and they differ.

`bashlex` finds the programs in the command. It is only used to know what to look up: when it
cannot read a command that `sh -n` accepts, nothing is looked up and nothing is reported.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import bashlex

SHELL = "/bin/sh"

# After these the next commands may run somewhere else, or find programs elsewhere, so what is
# looked up from here on could be wrong: the lookup stops.
_MOVES = {"cd", "pushd", "popd", "source", ".", "eval"}
_SETS = {"export", "declare", "typeset", "readonly", "local"}

# The indexes of the names the shell cannot find or run, one per line. The names are arguments, never
# part of the script, so nothing in a name can be taken for shell syntax.
_LOOKUP = (
    'i=0; for w do command -v -- "$w" >/dev/null 2>&1 || echo "$i"; i=$((i + 1)); done'
)


def shell_name() -> str:
    """ "bash" or "dash" ... whatever /bin/sh is on this machine."""
    return os.path.basename(os.path.realpath(SHELL))


def _syntax_error(action: str, cwd: Path) -> str | None:
    done = subprocess.run(
        [SHELL, "-n", "-c", action],
        check=False,
        cwd=cwd,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=10,
    )
    if done.returncode == 0:
        return None
    lines = [line for line in done.stderr.splitlines() if line.strip()]
    text = lines[0] if lines else f"it exited with code {done.returncode}"
    text = text.removeprefix(f"{SHELL}: ").removeprefix("-c: ")
    return re.sub(
        r"^(\d+): ", r"line \1: ", text
    )  # dash says "1: Syntax error", bash "line 1:"


def _collect(node: Any, commands: dict[int, Any], functions: set[str]) -> None:
    """Every command (and every function name) under `node`, in a tree of bashlex nodes."""
    if node.kind == "command":
        commands[id(node)] = node
    elif node.kind == "function":
        functions.add(node.name.word)
    for value in vars(node).values():
        for child in value if isinstance(value, list) else [value]:
            if hasattr(child, "kind"):
                _collect(child, commands, functions)


def programs(action: str) -> list[str]:
    """The program each command of `action` starts, in the order they come, for the ones that can
    be looked up. Left out: a name that an expansion builds (`$PYTHON`, `$(which x)`, `~/x`), one with
    a pattern in it, a function the string defines itself, and everything after a command that
    moves elsewhere or changes PATH."""
    try:
        tree = bashlex.parse(action)
    except Exception:  # noqa: BLE001 - bashlex fails in many ways on what it cannot read
        return []
    commands: dict[int, Any] = {}
    functions: set[str] = set()
    for node in tree:
        _collect(node, commands, functions)
    found = []
    for command in sorted(commands.values(), key=lambda c: c.pos[0]):
        words = [p for p in command.parts if p.kind == "word"]
        if any(
            p.kind == "assignment" and p.word.startswith("PATH=") for p in command.parts
        ):
            break
        if not words:
            continue
        first, name = words[0], words[0].word
        if getattr(first, "parts", None) or any(c in name for c in "*?[{"):
            continue
        if name not in functions:
            found.append(name)
        if name in _MOVES or (
            name in _SETS and any(w.word.startswith("PATH=") for w in words[1:])
        ):
            break
    return found


def _why(name: str, cwd: Path) -> str:
    if name.endswith("\r"):
        return f"`{name.rstrip()}` ends with a Windows line break (CRLF): save the command with plain line breaks"
    if "/" not in name:
        return f"`{name}` was not found on PATH"
    if (cwd / name).is_file():
        return f"`{name}` is not executable (uploads do not keep the executable bit): run it with `sh {name}`"
    where = "" if name.startswith("/") else " in the folder the command runs in"
    return f"`{name}` does not exist{where}"


def lookup(names: list[str], cwd: Path, env: dict[str, str]) -> str | None:
    """What is wrong with the names, as one sentence, or None when the shell can run all of them
    from `cwd` with `env`: a name with a slash is a path from `cwd`, any other is looked up on PATH
    (a builtin counts as found)."""
    if not names:
        return None
    done = subprocess.run(
        [SHELL, "-c", _LOOKUP, "sh", *names],
        check=False,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    gone = [names[int(i)] for i in done.stdout.split()]
    return "; ".join(_why(name, cwd) for name in gone) + "." if gone else None


def check(action: str, cwd: Path, env: dict[str, str]) -> str | None:
    """What is wrong with the hook command `action`, to be run in `cwd` with `env`, as one sentence,
    or None when it is fine."""
    if "\0" in action:
        return "The command contains a NUL character."
    try:
        error = _syntax_error(action, cwd)
        if error:
            return f"Shell syntax error (checked with {SHELL}, which is {shell_name()} here): {error}"
        return lookup(programs(action), cwd, env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Could not check the command with {SHELL}: {exc}"
