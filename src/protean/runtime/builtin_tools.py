"""The definitions of Protean's own tools, as a model is given them: the seven for working with
sub-agents (an agent that has sub-agents has all of them) and Bash."""

from typing import Any

from protean.providers.adapter import PDF

Tool = dict[str, Any]  # {"name", "description", "input_schema" (JSON Schema)}


def _text(description: str) -> dict[str, str]:
    return {"type": "string", "description": description}


def _flag(description: str) -> dict[str, str]:
    return {"type": "boolean", "description": description}


def _tool(name: str, description: str, *required: str, **properties: dict) -> Tool:
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
        },
    }


_NAME = _text("A name for the new instance, unique among your instances.")
_QUERY = _text(
    "What the instance has to do. It sees nothing of your conversation unless it was forked, so "
    "say everything it needs, and what to answer with."
)
_PERSISTENT = _flag(
    "Keep the instance and its history after this turn, so that it can be resumed or forked. "
    "When false, both are deleted as soon as its turn ends."
)
_BACKGROUND = _flag(
    "Run this turn as a background job: the call returns a job id at once, and you carry on. "
    "Ask for the result with check_job."
)
_JOB = _text("The id a background call returned.")

AGENT_TOOLS: tuple[Tool, ...] = (
    _tool(
        "spawn",
        "Create an instance of a sub-agent from its template and send it a query. Returns its "
        "answer, or a job id when it runs in the background.",
        "agent_name",
        "from_template",
        "query",
        agent_name=_NAME,
        from_template=_text("The name of the sub-agent template to create it from."),
        query=_QUERY,
        persistent=_PERSISTENT,
        background=_BACKGROUND,
    ),
    _tool(
        "fork",
        "Create an instance from an existing instance, copying its message history, and send it "
        "a query. The source instance is not changed.",
        "agent_name",
        "from_instance",
        "query",
        agent_name=_NAME,
        from_instance=_text("The name of the instance to copy."),
        query=_QUERY,
        persistent=_PERSISTENT,
        background=_BACKGROUND,
    ),
    _tool(
        "resume",
        "Send a further query to an existing instance. It keeps everything it has seen so far.",
        "agent_name",
        "query",
        agent_name=_text("The name of the instance."),
        query=_text("What the instance has to do next."),
        background=_BACKGROUND,
    ),
    _tool(
        "list_agents",
        "List the sub-agent templates you can create from, and the instances that exist, with "
        "whether each is working or idle.",
    ),
    _tool(
        "release",
        "Delete an instance you no longer need, with its message history. This frees one of the "
        "places its template's instances are limited to.",
        "agent_name",
        agent_name=_text("The name of the instance to delete."),
    ),
    _tool(
        "check_job",
        "Get the state of a background job, and its answer once it has finished.",
        "job_id",
        job_id=_JOB,
    ),
    _tool("cancel_job", "Stop a background job.", "job_id", job_id=_JOB),
)

_PICTURES = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/gif": "GIF",
    "image/webp": "WebP",
}


def bash(takes: frozenset[str]) -> Tool:
    """The bash tool, for a model that can be sent the images and documents in `takes`."""
    text = (
        "Run a command with bash and return what it printed and its exit code. Each command starts "
        "a new shell in your home directory (~): `cd` and exported variables do not carry over. A "
        "command that runs longer than the time limit is stopped."
    )
    pictures = [name for kind, name in _PICTURES.items() if kind in takes]
    files = (
        [f"{', '.join(pictures[:-1])} and {pictures[-1]} images"] if pictures else []
    )
    if PDF in takes:
        files.append("PDF files")
    if files:
        text += f" You can read {', and '.join(files)}, by running `cat` on the file."
    return _tool(
        "bash",
        text,
        "command",
        command=_text("The command, as it would be typed in a shell."),
    )
