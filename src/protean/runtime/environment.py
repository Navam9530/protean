"""The environment of a program Protean starts for a family: an MCP server now, a hook command later.

It is Protean's own environment, as Claude Code does for the hooks and MCP servers it starts, with
the values the family declares added on top (they win). One thing is taken out: when Protean runs
from a virtualenv (`uv run`), that virtualenv comes off PATH. Otherwise `python3` in a family's
command would be Protean's Python with Protean's packages, and a server could pass here and fail on
another machine.
"""

import os
import sys


def _same(a: str, b: str) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def child_env(declared: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if (
        sys.prefix != sys.base_prefix and "PATH" in env
    ):  # Protean runs from a virtualenv
        own = os.path.join(sys.prefix, "bin")
        entries = env["PATH"].split(
            os.pathsep
        )  # an empty entry means "here": left as it is
        env["PATH"] = os.pathsep.join(e for e in entries if not e or not _same(e, own))
        if "VIRTUAL_ENV" in env and _same(env["VIRTUAL_ENV"], sys.prefix):
            del env["VIRTUAL_ENV"]
    env.update(declared or {})
    return env
