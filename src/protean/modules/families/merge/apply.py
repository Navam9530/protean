"""Add an import to a draft: preview what would happen, then do it. How the two are combined, and
what clashes, is worked out in `plan.py`."""

import shutil

from protean.core.errors import INTERNAL, UNRESOLVED, AppError
from protean.core.storage import read_json
from protean.family import ignore, prompt_sections
from protean.family.validation import safety
from protean.modules.families import drafts as store
from protean.modules.families.merge.plan import hook_warnings, name_clashes, plan
from protean.modules.families.merge.schemas import (
    MergePreview,
    MergeRequest,
    MergeTarget,
)
from protean.modules.families.schemas import DraftDoc, FamilyOut


def preview(name: str, target: MergeTarget) -> MergePreview:
    """What merging would add and what clashes. Changes nothing."""
    m = plan(name, target, {})
    return MergePreview(
        added=m.added,
        merged=m.merged,
        conflicts=m.conflicts,
        renamed=m.renames,
        warnings=[*name_clashes(m.family.get("agents")), *hook_warnings(m)],
    )


def merge(name: str, request: MergeRequest) -> FamilyOut:
    """Add the import to the draft with the user's answers, then delete the import folder."""
    m = plan(name, request, request.resolutions)
    if m.conflicts:  # nothing has been written yet: this changes nothing
        shown = ", ".join(c.agent_id for c in m.conflicts)
        raise AppError(409, UNRESOLVED, f"Settle the conflicts first: {shown}.")
    # Check the limits (and ids) of the merged result before touching the disk.
    files = [p for src, _ in m.copies for p in ignore.files(src) if p.is_file()]
    extra = (len(files), sum(p.stat().st_size for p in files))
    safety.check_draft(m.draft_dir, m.family, m.prompts, extra)
    try:
        for src, dst in m.copies:
            shutil.rmtree(dst, ignore_errors=True)  # a leftover from a removed item
            ignore.copy(src, dst)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise AppError(500, INTERNAL, f"Could not copy the files: {reason}.") from exc
    # family.json and the prompts go last: if copying failed above, the draft still lists nothing
    # new (the copied folders would only be unlisted leftovers).
    rewritten = prompt_sections.refresh(
        m.draft_dir,
        read_json(m.draft_dir / "family.json") or {},
        m.family,
        m.prompts,
    )
    m.prompts.update(rewritten)
    store.write_files(m.draft_dir, DraftDoc(family=m.family, prompts=m.prompts))
    store.make_settings(name)  # the agents that were added
    shutil.rmtree(m.import_dir, ignore_errors=True)  # used up
    return store.read(name).model_copy(update={"rewritten": list(rewritten)})
