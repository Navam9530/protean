"""Save a draft as a family: check it completely, then promote it into families/<name>/.

A stream (stages schema, agents, keys, configuration, readiness, tools, workspace, promote, then `done` or
`error`). The draft is checked the same way an import is, plus the values, then readiness (its MCP
servers are started and its hook commands read: see `runtime/readiness.py`), then the workspace.
Promoting copies exactly what family.json lists, bumps the version if the family changed (or, on a
first save, if the person asked), swaps the folder in, and deletes the draft. A draft that fails stays as it is, so nothing is lost.
"""

import contextlib
import shutil
import uuid
from collections.abc import AsyncGenerator

from protean import config
from protean.core.errors import BUSY, INTERNAL, INVALID_FAMILY, NOT_FOUND, AppError
from protean.core.sse import Event
from protean.core.storage import read_json
from protean.family import settings as settings_store
from protean.family import values, version
from protean.family.folder import (
    copy_family,
    differs,
    family_json,
    read_prompts,
    replace_folder,
)
from protean.family.schemas import read_family
from protean.family.validation import collect, integrity, limits
from protean.family.validation.stream import Checked, validate
from protean.runtime import agent_info, readiness, tool_budget
from protean.runtime.mcp import oauth

_saving: set[str] = (
    set()
)  # the drafts being saved: a second save of one is refused, not run beside it


def _size(folder) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def _saved_version(saved) -> str | None:
    """The version of the saved family, or None when there is none (or it cannot be read)."""
    try:
        return read_family(saved).family_version
    except AppError:
        return None


def _settings(scope: settings_store.Scope, name: str) -> dict:
    return {k: v.changed() for k, v in settings_store.read_all(scope, name).items()}


def _promote(name: str, kind: version.Bump | None) -> dict:
    """Copy the draft into families/. Synchronous with no awaits, like every draft operation.

    The draft may have been edited since it was checked, so what is promoted is checked again.
    """
    draft, saved = config.DRAFTS_DIR / name, config.FAMILIES_DIR / name
    family = read_family(draft)
    missing = integrity.missing(draft, family)
    if missing:
        raise AppError(
            422,
            INVALID_FAMILY,
            f"Files that family.json needs are missing: {', '.join(missing[:8])}",
        )
    before = _saved_version(saved)
    tmp = config.FAMILIES_DIR / f".{name}.{uuid.uuid4().hex}"
    try:
        copy_family(draft, tmp, family)
        changed = before is None or differs(tmp, saved)
        # an edit of a saved family goes up from the saved version, a patch unless told; a first
        # save keeps the draft's version unless the person chose to bump it
        bumped = changed if before is not None else kind is not None
        if bumped:
            base = before if before is not None else family.family_version
            family = family.model_copy(
                update={"family_version": version.bump(base, kind or "patch")}
            )
            (tmp / "family.json").write_text(family_json(family), encoding="utf-8")
        if changed:
            replace_folder(saved, tmp)
        elif before is not None:
            family = family.model_copy(
                update={"family_version": before}
            )  # nothing to save
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise AppError(500, INTERNAL, f"Could not save the family: {reason}.") from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)  # gone already when it was swapped in
    settings_changed = before is not None and _settings("draft", name) != _settings(
        "family", name
    )
    values.promote(name)  # values are settings: they follow every save, changed or not
    settings_store.promote(name)
    oauth.forget(
        "draft", name
    )  # the sign-ins went with them: what is in memory is stale
    oauth.forget("family", name)
    shutil.rmtree(draft, ignore_errors=True)
    return {
        "name": name,
        "familyVersion": family.family_version,
        "bumped": bumped,
        "changed": changed,
        "settingsChanged": settings_changed,
    }


async def save(name: str, kind: version.Bump | None) -> AsyncGenerator[Event]:
    draft = config.DRAFTS_DIR / name
    if not (draft / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no draft named “{name}”.")
    if name in _saving:  # two checks at once would start the same servers twice
        raise AppError(409, BUSY, f"“{name}” is already being saved.")
    _saving.add(name)
    stage = ""
    try:
        checked = Checked()
        async for event, data in validate(draft, checked):
            if event == "stage" and data["state"] == "running":
                stage = data["id"]
            yield event, data

        unwritten = collect.prompt_issues(
            read_json(draft / "family.json") or {}, read_prompts(draft)
        )
        if unwritten:
            stage = "agents"
            n = len(unwritten)
            raise AppError(
                422,
                INVALID_FAMILY,
                f"{n} agent{' has' if n == 1 else 's have'} no prompt.",
                [i.dump() for i in unwritten],
            )

        stage = "keys"
        yield "stage", {"id": stage, "state": "running"}
        lacking = collect.value_issues(
            "draft", name, read_json(draft / "family.json") or {}
        )
        if lacking:
            n = len(lacking)
            raise AppError(
                422,
                INVALID_FAMILY,
                f"{n} value{' is' if n == 1 else 's are'} not set. Set them where the names "
                "are listed, or remove the names you don’t need.",
                [i.dump() for i in lacking],
            )
        yield "stage", {"id": stage, "state": "done"}

        stage = "configuration"
        yield "stage", {"id": stage, "state": "running"}
        wrong = agent_info.issues("draft", name, read_json(draft / "family.json") or {})
        if wrong:
            n = len(wrong)
            raise AppError(
                422,
                INVALID_FAMILY,
                f"{n} runtime setting{' needs' if n == 1 else 's need'} attention.",
                [i.dump() for i in wrong],
            )
        yield "stage", {"id": stage, "state": "done"}

        assert checked.family
        # aclosing: if the stream is closed, the check stops the servers it started right now
        listed: tool_budget.Listed = {}
        async with contextlib.aclosing(
            readiness.check(draft, checked.family, name, listed)
        ) as events:
            async for event, data in events:
                if event == "stage" and data["state"] == "running":
                    stage = data["id"]
                yield event, data

        async with contextlib.aclosing(
            tool_budget.check(checked.family, name, listed)
        ) as events:
            async for event, data in events:
                if event == "stage" and data["state"] == "running":
                    stage = data["id"]
                yield event, data

        stage = "workspace"
        yield "stage", {"id": stage, "state": "running"}
        config.FAMILIES_DIR.mkdir(parents=True, exist_ok=True)
        limits.check_space(config.FAMILIES_DIR, _size(draft))
        yield "stage", {"id": stage, "state": "done"}

        stage = "promote"
        yield "stage", {"id": stage, "state": "running"}
        result = _promote(name, kind)
        note = f"version {result['familyVersion']}"
        if not result["changed"]:
            note = "runtime settings" if result["settingsChanged"] else "no changes"
        yield "stage", {"id": stage, "state": "done", "note": note}
        yield "done", result
    except AppError:
        if stage:
            yield "stage", {"id": stage, "state": "error"}
        raise
    finally:
        _saving.discard(name)
