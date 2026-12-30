"""The definitions of Protean's own tools, as a model is given them: Bash, and those for working with
sub-agents and background runs. Which of them an agent gets depends on what it has, and on whether
it and every agent above it are persistent: only then may it run things in the background."""

from typing import Any

from protean.providers.adapter import PDF

Tool = dict[str, Any]  # {"name", "description", "input_schema" (JSON Schema)}

FAMILY = ("create", "resume", "get_state", "stop", "delete")  # all but Bash

CONDITIONAL = (  # what the asterisks of "Reveal tools" mean
    "Depends on this agent and every agent above it being persistent. If they are: `background` "
    "and `stop`. If not: neither, and `delete` if it has sub-agents."
)


def _text(description: str) -> dict[str, str]:
    return {"type": "string", "description": description}


def _flag(description: str) -> dict[str, str]:
    return {"type": "boolean", "description": description}


def _tool(name: str, description: str, /, *required: str, **properties: dict) -> Tool:
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
        },
    }


def given(
    *,
    sub_agents: bool,
    shell: bool,
    background: bool,
    takes: frozenset[str] = frozenset(),
) -> list[Tool]:
    """The tools of an agent. `background`: it and every agent above it are persistent; `takes`
    are the images and documents its model can be sent."""
    background = background and (sub_agents or shell)
    found = [_create(background), _resume(background)] if sub_agents else []
    if shell:
        found.append(bash(takes, background))
    if sub_agents or background:
        found.append(_get_state(sub_agents, background))
    if background:
        found.append(_stop(sub_agents))
    elif sub_agents:
        found.append(_DELETE)
    return found


def possible(
    *, sub_agents: bool, shell: bool, root: bool, takes: frozenset[str] = frozenset()
) -> list[tuple[Tool, bool, frozenset[str]]]:
    """Every tool an agent may be given, whatever it is created as: each with whether only some
    of its instances get it, and which of its parameters only some do. The root is always
    persistent, so all of its are certain."""
    most = given(sub_agents=sub_agents, shell=shell, background=True, takes=takes)
    if root:
        return [(tool, False, frozenset()) for tool in most]
    others = {
        tool["name"]: tool
        for tool in given(
            sub_agents=sub_agents, shell=shell, background=False, takes=takes
        )
    }
    found = []
    for tool in most:
        plain = others.pop(tool["name"], None)
        extra = (
            frozenset(tool["input_schema"]["properties"])
            - frozenset(plain["input_schema"]["properties"])
            if plain
            else frozenset()
        )
        found.append((tool, plain is None, extra))
    return [*found, *((tool, True, frozenset()) for tool in others.values())]


# ---- sub-agents -------------------------------------------------------------------------------------------


def _create(background: bool) -> Tool:
    waits = (
        "With `background` (the default) this returns at once and its reply reaches you later "
        "as a message; without it you wait for the reply."
        if background
        else "You wait for its reply."
    )
    properties = {
        "agent_name": _text(
            "A name for the new instance, not used before in this chat: letters, digits, “-”, "
            "“_” and “.”."
        ),
        "from": _text(
            "The name of a sub-agent, for a fresh instance of it, or of one of your instances, "
            "to fork it."
        ),
        "query": _text("What it has to do."),
        "persistent": _flag(
            "Keep it and its history after it has replied, so that you can resume it. Default "
            "true; with false it is released once it has replied."
        ),
    }
    if background:
        properties["background"] = _flag("Run it in the background. Default true.")
    return _tool(
        "create",
        "Create an instance of one of your sub-agents and give it something to do. "
        f"{waits} You are sent only its final reply. A fresh instance knows nothing of your "
        "conversation, so put everything it needs into `query`, and say what to answer with. "
        "Naming one of your instances in `from` forks it instead: the new one starts with a copy "
        "of that instance's history, and the source is left as it is.",
        "agent_name",
        "from",
        "query",
        **properties,
    )


def _resume(background: bool) -> Tool:
    properties = {
        "agent_name": _text("The name of your instance."),
        "query": _text("What to tell it."),
    }
    how = "You wait for its reply."
    if background:
        properties["background"] = _flag("Run it in the background. Default true.")
        how = (
            "With `background` (the default) this returns at once and its reply reaches you "
            "later as a message; a busy instance reads this at its next step. Without it you wait "
            "for the reply."
        )
    return _tool(
        "resume",
        f"Give one of your instances something more to do. It keeps everything it has seen. {how}",
        "agent_name",
        "query",
        **properties,
    )


def _get_state(sub_agents: bool, background: bool) -> Tool:
    what = "your instances" if sub_agents else "your background commands"
    if sub_agents and background:
        what = "your instances and background commands"
    return _tool(
        "get_state",
        f"See what {what} are doing, without disturbing them. With `name`, one of them in more "
        "detail.",
        name=_text("The one to see in detail."),
    )


def _stop(sub_agents: bool) -> Tool:
    text = "Stop one of your background commands."
    if sub_agents:
        text = (
            "Stop what one of your instances or background commands is doing, with everything "
            "under it. With `delete`, an instance is deleted as well and can no longer be resumed."
        )
    return _tool(
        "stop",
        text,
        "name",
        name=_text("The instance or background command."),
        delete=_flag("Also delete the instance. Not for a command. Default false."),
    )


_DELETE = _tool(
    "delete",
    "Delete one of your instances, with everything under it, once you no longer need it. Its "
    "history stays, and it can still be forked.",
    "name",
    name=_text("The instance."),
)


# ---- bash -------------------------------------------------------------------------------------------------

_PICTURES = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/gif": "GIF",
    "image/webp": "WebP",
}


def bash(takes: frozenset[str], background: bool = False) -> Tool:
    """The bash tool, for a model that can be sent the images and documents in `takes`."""
    text = (
        "Run a command with bash and return what it printed and its exit code. Each command starts "
        "a new shell in your home directory (~): `cd` and exported variables do not carry over. A "
        "command that runs longer than the time limit is stopped."
    )
    properties = {"command": _text("The command, as it would be typed in a shell.")}
    if background:
        text += (
            " With `background`, it has no time limit: this returns at once with a job id and the "
            "file its output goes to, and you are told when it ends. Use it instead of `&` for "
            "what takes long or does not end, such as a server."
        )
        properties["background"] = _flag("Run it in the background. Default false.")
    pictures = [name for kind, name in _PICTURES.items() if kind in takes]
    files = (
        [f"{', '.join(pictures[:-1])} and {pictures[-1]} images"] if pictures else []
    )
    if PDF in takes:
        files.append("PDF files")
    if files:
        text += f" You can read {', and '.join(files)}, by running `cat` on the file."
    return _tool("bash", text, "command", **properties)
