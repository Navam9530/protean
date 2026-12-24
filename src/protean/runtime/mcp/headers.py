"""The headers Protean sends to an http MCP server, worked out the way Claude Code does it: the
values of the entry's `clientHeaders`, and on top of them whatever its `headersHelper` prints.

The helper is a shell command (run with `sh -c`, in the family folder, with the environment any other
command of the family gets) that prints one JSON object of header names and values. It runs each time
the headers are needed, so a short-lived token can come from it. A header it prints replaces a static
header of the same name (names are not case-sensitive); the other static headers are still sent. When
the result has an `Authorization`, the server does not sign in: it is the server's own credential.

Nothing here imports the MCP SDK, so a family with no servers to check never loads it.
"""

import asyncio
import json
import re
from pathlib import Path

from protean import config
from protean.core.patterns import HEADER_NAME_PATTERN
from protean.family import values
from protean.family.schemas import McpEntry
from protean.runtime import processes, shell
from protean.runtime.environment import child_env
from protean.runtime.mcp.failure import Failure

FIELD = "headersHelper"


def has_authorization(headers: dict[str, str]) -> bool:
    return any(name.lower() == "authorization" for name in headers)


def merge(static: dict[str, str], dynamic: dict[str, str]) -> dict[str, str]:
    """`static` with every header of `dynamic` on top: a header of the same name is replaced."""
    names = {name.lower(): name for name in static}
    merged = dict(static)
    for name, value in dynamic.items():
        merged.pop(names.get(name.lower(), ""), None)
        merged[name] = value
    return merged


def _printed(out: bytes) -> dict[str, str]:
    """The headers the helper printed. What it printed is never shown in a message: it is a
    credential, or it is about to be one."""
    try:
        data = json.loads(out)
    except ValueError:
        raise Failure(
            FIELD,
            "The command must print one JSON object of header names and values. What it "
            "printed is not JSON (it is not shown here, as it may be a credential).",
        ) from None
    if not isinstance(data, dict):
        raise Failure(
            FIELD,
            "The command must print one JSON object of header names and values, "
            "not a list or a single value.",
        )
    for name, value in data.items():
        if not re.fullmatch(HEADER_NAME_PATTERN, name):
            raise Failure(FIELD, f"“{name}” is not a valid header name.")
        if not isinstance(value, str):
            raise Failure(FIELD, f"The value of {name} must be text.")
        if any(c in value for c in "\r\n\0"):
            raise Failure(FIELD, f"The value of {name} has a line break in it.")
    return data


def _tail(err: bytes) -> str:
    lines = [ln.rstrip()[:500] for ln in err.decode(errors="replace").splitlines()]
    lines = [ln for ln in lines if ln.strip()][-config.STDERR_LINES :]
    return "\nLast output:\n" + "\n".join(lines) if lines else ""


async def run_helper(command: str, folder: Path) -> dict[str, str]:
    """Run the helper and give back the headers it printed. Raises `Failure` (field
    `headersHelper`) when it cannot run, takes too long, fails, or prints something else."""
    env = child_env()
    problem = await asyncio.to_thread(shell.check, command, folder, env)
    if problem:
        raise Failure(FIELD, problem)
    try:
        proc = await asyncio.create_subprocess_exec(
            shell.SHELL,
            "-c",
            command,
            cwd=folder,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        raise Failure(
            FIELD, f"The command could not be started: {exc.strerror or exc}."
        ) from None
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(), config.HEADERS_HELPER_TIMEOUT
        )
    except TimeoutError:
        raise Failure(
            FIELD,
            f"The command did not finish within {config.HEADERS_HELPER_TIMEOUT} s.",
        ) from None
    finally:
        if proc.returncode is None:  # timed out, or the check was stopped
            await processes.stop(proc)
    if proc.returncode != 0:
        raise Failure(
            FIELD, f"The command exited with code {proc.returncode}.{_tail(err)}"
        )
    return _printed(out)


async def assemble(
    server: McpEntry, given: values.McpValues, folder: Path
) -> dict[str, str]:
    """The headers to send to `server`: the values of its `clientHeaders` that are set, then what
    its `headersHelper` prints, over them."""
    headers = {
        name: given.client_headers[name]
        for name in server.client_headers or []
        if name in given.client_headers
    }
    if server.headers_helper:
        headers = merge(headers, await run_helper(server.headers_helper, folder))
    return headers
