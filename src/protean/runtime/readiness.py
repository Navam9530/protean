"""The `readiness` stage of a save: do the family's MCP servers answer, and do its hook commands
parse and start programs that are there.

It comes after the `keys` stage (every value is set) and before anything is written. A hook command
is never run, and no MCP tool is ever called. What is run is what reaches a server: the servers
Protean starts (in the draft's own folders, where the author's installs are) and a server's headers
command. A server that wants a sign-in must already be signed in to: signing in needs a person, so
it is done beforehand from the editor, never in here. Each agent's servers come first, in the order
of the tree, a few at a time; then the family's hooks. Everything found is reported, then the stage
fails once, with every problem pinned to its place like the issues of the other stages.

Events: `stage` (readiness), `ready` for each server and hook ({kind, agentId, id, state:
running|ok|warning|error, message?, detail?}) and `warning`.
"""

import asyncio
import logging
import os
import time
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from protean import config
from protean.core.errors import CONFLICT, NOT_READY, AppError
from protean.core.sse import Event
from protean.family import values
from protean.family.issue import Issue
from protean.family.schemas import Family, Hook, McpEntry, walk_agents
from protean.runtime import shell
from protean.runtime.environment import child_env
from protean.runtime.mcp import headers as headers_of
from protean.runtime.mcp import oauth
from protean.runtime.mcp.failure import Failure

if TYPE_CHECKING:  # the SDK behind it is half a second of startup: it is imported when a save first needs it
    from protean.runtime.mcp import client as mcp

log = logging.getLogger(__name__)

Result = tuple[
    dict, list[Issue], list[str]
]  # the `ready` event, its issues, its warnings


def _every_value(secrets: values.Secrets) -> list[str]:
    """Every value the family keeps, the longest first, so that none can show in a message."""
    found: set[str] = set()
    for servers in secrets.mcps.values():
        for each in servers.values():
            found |= {*each.client_headers.values(), *each.server_env.values()}
            if each.oauth_client_secret:
                found.add(each.oauth_client_secret)
    for skills in secrets.skills.values():
        for env in skills.values():
            found |= set(env.values())
    for hooks in secrets.hooks.values():
        for env in hooks.values():
            found |= set(env.values())
    return sorted((v for v in found if len(v) >= 4), key=len, reverse=True)


def _hider(secrets: list[str]) -> Callable[[str], str]:
    def hide(text: str) -> str:
        for secret in secrets:
            text = text.replace(secret, "•••")
        return text

    return hide


def _starting(server: McpEntry) -> str:
    """What is being started or reached, to show while it runs."""
    if server.managed_by == "external":
        return server.url or ""
    return " ".join([server.command or "", *(server.args or [])])


def _seen(probed: mcp.Probed, seconds: float) -> str:
    n = len(probed.tools or [])
    tools = "" if probed.tools is None else f"{n} tool{'' if n == 1 else 's'}"
    return " · ".join(
        p for p in (probed.era, probed.server, tools, f"{seconds:.1f} s") if p
    )


async def reach(
    scope: values.Scope,
    folder: Path,
    name: str,
    agent_id: str,
    server: McpEntry,
    given: values.McpValues,
    more: list[str],
) -> mcp.Probed:
    """Start (or reach) one server with its values, as it would run, and ask it. `folder` is the
    draft's or the saved family's. What is found out on the way that must not show (headers,
    tokens) is added to `more`. Raises `Failure`."""
    from protean.runtime.mcp import client as mcp

    env = {
        n: given.server_env[n] for n in server.server_env or [] if n in given.server_env
    }
    for var, value in env.items():
        if "\0" in value:
            raise Failure("serverEnv", f"The value of {var} contains a NUL character.")
    where = folder / "mcps" / agent_id / server.cwd if server.cwd else folder
    headers = await headers_of.assemble(server, given, folder)
    more += [v for v in headers.values() if len(v) >= 4]
    auth = None
    signing = oauth.target(scope, name, agent_id, server, given)
    if signing and not headers_of.has_authorization(headers):
        auth = oauth.auth_for(signing)
        more += oauth.secrets_of(signing)
    return await mcp.probe(server, where, child_env(env), headers, auth)


def masker(secrets: values.Secrets, more: list[str]) -> Callable[[str], str]:
    """Hides every value the family keeps, and what was found out on the way, in a message."""
    return _hider(sorted([*_every_value(secrets), *more], key=len, reverse=True))


async def _server(
    draft: Path,
    name: str,
    agent_id: str,
    server: McpEntry,
    given: values.McpValues,
    hide: Callable[[str], str],
    listed: dict[tuple[str, str], list],
) -> Result:
    from protean.runtime.mcp import client as mcp

    where = {"kind": "mcp", "agentId": agent_id, "id": server.id}
    issues: list[Issue] = []
    warnings: list[str] = []
    more: list[
        str
    ] = []  # what is found out on the way and must not show: headers, tokens

    def add(severity: mcp.Severity, field: str | None, message: str) -> str:
        message = _hider(sorted(more, key=len, reverse=True))(hide(message))
        issues.append(
            Issue(
                severity=severity,
                message=message,
                kind="mcp",
                agent_id=agent_id,
                item_id=server.id,
                field=field,
            )
        )
        return message

    started = time.monotonic()
    try:
        probed = await reach("draft", draft, name, agent_id, server, given, more)
    except Failure as failed:
        message = add("error", failed.field, failed.message)
        return {**where, "state": "error", "message": message}, issues, warnings
    except Exception as exc:  # one server's surprise must not end the whole check
        log.exception(
            "Checking the MCP server %s of %s failed unexpectedly", server.id, agent_id
        )
        message = add(
            "error", None, f"It could not be checked: {type(exc).__name__}: {exc}"
        )
        return {**where, "state": "error", "message": message}, issues, warnings

    listed[(agent_id, server.id)] = probed.described
    notes = [add("warning", None, probed.note)] if probed.note else []
    wrong: list[str] = []  # two tools that would end up with one name
    for severity, field, text in mcp.tool_issues(server, probed.tools or []):
        (wrong if severity == "error" else notes).append(add(severity, field, text))
    detail = _seen(probed, time.monotonic() - started)
    if wrong:
        return (
            {**where, "state": "error", "message": " ".join(wrong), "detail": detail},
            issues,
            [],
        )
    event = {**where, "state": "warning" if notes else "ok", "detail": detail}
    if notes:
        event["message"] = " ".join(notes)
    warnings += [f"MCP server “{server.id}” of “{agent_id}”: {n}" for n in notes]
    return event, issues, warnings


async def _hook(
    draft: Path,
    agent_id: str,
    hook: Hook,
    secrets: values.Secrets,
    hide: Callable[[str], str],
) -> Result:
    folder = draft / "hooks" / agent_id / hook.cwd if hook.cwd else draft
    given = secrets.hooks.get(agent_id, {}).get(hook.id, {})
    env = child_env({n: given[n] for n in hook.env or [] if n in given})
    problem = await asyncio.to_thread(shell.check, hook.action, folder, env)
    where = {"kind": "hook", "agentId": agent_id, "id": hook.id}
    if problem is None:
        return {**where, "state": "ok"}, [], []
    message = hide(problem)
    issue = Issue(
        severity="error",
        message=message,
        kind="hook",
        agent_id=agent_id,
        item_id=hook.id,
        field="action",
    )
    return {**where, "state": "error", "message": message}, [issue], []


def _duplicate_ports(family: Family) -> dict[tuple[str, str], str]:
    """The harness http servers that use a port another one of the family already uses: they cannot
    both listen on it. By (agent id, server id), with what to say."""
    from protean.runtime.mcp import client as mcp

    claimed: dict[int, str] = {}
    found: dict[tuple[str, str], str] = {}
    for agent in walk_agents(family.agents):
        for server in agent.mcps:
            if (
                server.managed_by != "harness"
                or server.transport != "http"
                or not server.url
            ):
                continue
            try:
                host, port = mcp.address(server.url)
            except mcp.Failure:
                continue  # an address that is not valid is reported when it is reached
            if not mcp.is_loopback(host):
                continue
            if port in claimed:
                found[(agent.id, server.id)] = (
                    f"Port {port} is also used by {claimed[port]}: two servers cannot "
                    "both listen on it."
                )
            else:
                claimed[port] = f"“{server.id}” of “{agent.id}”"
    return found


async def check(
    draft: Path,
    family: Family,
    name: str,
    listed: dict[tuple[str, str], list] | None = None,
) -> AsyncGenerator[Event]:
    """The events of the stage, ending in an AppError when anything did not pass. `listed` is
    filled with the tools each server lists, by (agent, server)."""
    listed = {} if listed is None else listed
    stage = "readiness"
    yield "stage", {"id": stage, "state": "running"}
    servers = [
        (agent.id, m) for agent in walk_agents(family.agents) for m in agent.mcps
    ]
    hooks = [(agent.id, h) for agent in walk_agents(family.agents) for h in agent.hooks]
    if not servers and not hooks:
        yield "stage", {"id": stage, "state": "done", "note": "nothing to check"}
        return
    if os.name != "posix":
        raise AppError(
            422,
            NOT_READY,
            "Servers and hook commands are checked on Linux and macOS only for now.",
        )
    before = (draft / "family.json").read_bytes()
    secrets = values.read("draft", name)
    hide = _hider(_every_value(secrets))
    duplicates = _duplicate_ports(family) if servers else {}

    results: dict[int, Result] = {}
    queue: asyncio.Queue[Event | None] = asyncio.Queue()
    gates = {
        True: asyncio.Semaphore(config.REMOTE_PROBES_AT_ONCE),
        False: asyncio.Semaphore(config.LOCAL_PROBES_AT_ONCE),
    }

    async def one(index: int, agent_id: str, server: McpEntry) -> None:
        where = {"kind": "mcp", "agentId": agent_id, "id": server.id}
        if (agent_id, server.id) in duplicates:
            message = duplicates[(agent_id, server.id)]
            issue = Issue(
                severity="error",
                message=message,
                kind="mcp",
                agent_id=agent_id,
                item_id=server.id,
                field="url",
            )
            results[index] = (
                {**where, "state": "error", "message": message},
                [issue],
                [],
            )
            queue.put_nowait(("ready", results[index][0]))
            return
        async with gates[server.managed_by == "external"]:
            starting = {**where, "state": "running", "detail": hide(_starting(server))}
            queue.put_nowait(("ready", starting))
            given = secrets.mcps.get(agent_id, {}).get(server.id, values.McpValues())
            results[index] = await _server(
                draft, name, agent_id, server, given, hide, listed
            )
            queue.put_nowait(("ready", results[index][0]))

    tasks = [
        asyncio.create_task(one(i, agent_id, server))
        for i, (agent_id, server) in enumerate(servers)
    ]

    async def finish() -> None:
        await asyncio.gather(*tasks, return_exceptions=True)
        queue.put_nowait(None)

    closer = asyncio.create_task(finish())
    try:
        while (event := await queue.get()) is not None:
            yield event
    finally:  # the stream was closed: nothing may be left running
        for task in (*tasks, closer):
            task.cancel()
        await asyncio.gather(*tasks, closer, return_exceptions=True)

    issues: list[Issue] = []
    warnings: list[str] = []
    for index in range(len(servers)):
        _, found, said = results[index]
        issues += found
        warnings += said
    for agent_id, hook in hooks:
        event, found, said = await _hook(draft, agent_id, hook, secrets, hide)
        yield "ready", event
        issues += found
        warnings += said

    if (draft / "family.json").read_bytes() != before:
        raise AppError(
            409,
            CONFLICT,
            "The draft was edited while it was being checked. Save again.",
        )
    for message in warnings:
        yield "warning", {"message": message}
    errors = [i for i in issues if i.severity == "error"]
    if errors:
        bad = len({(i.kind, i.agent_id, i.item_id) for i in errors})
        total = len(servers) + len(hooks)
        raise AppError(
            422,
            NOT_READY,
            f"{bad} of {total} servers and hook commands did not pass. Nothing was saved: "
            f"fix {'it' if bad == 1 else 'them'} and save again.",
            [i.dump() for i in sorted(issues, key=lambda i: i.severity != "error")],
        )
    note = f"{len(servers)} server{'' if len(servers) == 1 else 's'}, "
    note += f"{len(hooks)} hook{'' if len(hooks) == 1 else 's'}"
    yield (
        "stage",
        {"id": stage, "state": "warning" if warnings else "done", "note": note},
    )
