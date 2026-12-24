from fastapi import APIRouter, Response, UploadFile
from fastapi.responses import StreamingResponse

from protean.core.patterns import ItemId, Name
from protean.core.sse import sse_response
from protean.family.issue import Issue
from protean.identity import profile
from protean.integrations.github import availability
from protean.modules.drafts import save, store, uploads
from protean.modules.drafts.merge import service as merge
from protean.modules.drafts.merge.schemas import MergePreview, MergeRequest, MergeTarget
from protean.modules.drafts.schemas import (
    Blank,
    DraftEdit,
    DraftOut,
    DraftSource,
    DraftSummary,
    PromptSections,
    PromptSectionsRequest,
    Saved,
    SaveRequest,
    Uploaded,
)

router = APIRouter(prefix="/drafts", tags=["drafts"])


@router.get("", response_model=list[DraftSummary])
async def list_drafts() -> list[DraftSummary]:
    """Families being built, newest first."""
    return store.list_drafts()


@router.post("", response_model=DraftOut, status_code=201)
async def create_draft(source: DraftSource, response: Response) -> DraftOut:
    """Start a draft from nothing, from a saved family (to edit it) or from a finished import.

    409 when the name is taken here, or (signed in with GitHub) is already a repo on your account.
    200 instead of 201 when an edit of that saved family already exists.
    """
    if isinstance(source, Blank):
        await availability.ensure_free(profile.get().owner, source.repo)
    draft, created = store.create(source)
    if not created:
        response.status_code = 200
    return draft


@router.get("/{name}", response_model=DraftOut)
async def get_draft(name: Name) -> DraftOut:
    return store.read(name)


@router.get("/{name}/issues", response_model=list[Issue])
async def get_issues(name: Name) -> list[Issue]:
    """What is wrong, or worth fixing, in the draft as it is on disk: errors stop a save, warnings
    do not. The autosave answers with the same list (and so does opening the draft); this is for
    when something changed on disk that no autosave of family.json will report. The editor asks
    here (`refreshIssues`) after:

    1. an upload of a folder for an MCP server (its `cwd`);
    2. an upload of a folder for a hook;
    3. an upload of a skill folder that is already listed (its files changed, family.json did not);
    4. a successful sign-in to an MCP server (a failed save's "needs a sign-in" is out of date).
    """
    return store.issues(name)


@router.post("/{name}/prompt-sections", response_model=PromptSections)
async def draft_prompt_sections(
    name: Name, request: PromptSectionsRequest
) -> PromptSections:
    """The blocks of an agent's prompt that need the draft's folders: the tools block (the same for
    every agent that has sub-agents) and, for each agent in `skills`, the block of the skills listed
    for it, read from their SKILL.md files in the draft. Reads only; the UI writes them into the
    prompts (see family/prompt_sections.py)."""
    return store.blocks(name, request)


@router.put("/{name}", response_model=Saved)
async def save_draft(name: Name, doc: DraftEdit) -> Saved:
    """Autosave the whole draft. Only checks that it is safe to store; it may be incomplete.

    409 `conflict` when `baseUpdatedAt` is older than the draft: it was changed elsewhere.
    """
    return Saved(updated_at=store.write(name, doc), issues=store.issues(name))


@router.delete("/{name}", status_code=204)
async def discard_draft(name: Name) -> Response:
    store.discard(name)
    return Response(status_code=204)


@router.put("/{name}/agents/{agent_id}/{kind}/{item_id}", response_model=Uploaded)
async def upload_item(
    name: Name,
    agent_id: ItemId,
    kind: uploads.Kind,
    item_id: ItemId,
    files: list[UploadFile],
) -> Uploaded:
    """Upload a skill, MCP server or hook folder for an agent, replacing an earlier upload. `kind`
    is skills, mcps or hooks; `item_id` is the skill's id, or the `cwd` of the server or hook.

    Multipart, one `files` part per file named by its relative path ("my-skill/SKILL.md"); the
    top folder name is dropped. A skill needs a SKILL.md at its top; nothing else is checked.
    Only writes files: the UI lists the item in family.json through autosave.
    """
    named = [(f.filename or "", f.file) for f in files]
    return Uploaded(files=uploads.put(name, agent_id, kind, item_id, named))


@router.post("/{name}/merge/preview", response_model=MergePreview)
async def preview_merge(name: Name, target: MergeTarget) -> MergePreview:
    """What adding an import under `parentId` would do, and what clashes. Changes nothing.

    `mode`: append adds the import's root as a sub-agent of `parentId`; merge merges it into
    `parentId`.
    """
    return merge.preview(name, target)


@router.post("/{name}/merge", response_model=DraftOut)
async def merge_import(name: Name, request: MergeRequest) -> DraftOut:
    """Add the import under `parentId`, then delete the import folder. 409 `unresolved_conflicts`
    (and nothing changes) unless `resolutions` settles every conflict the preview listed."""
    return merge.merge(name, request)


@router.post("/{name}/save")
async def save_draft_as_family(
    name: Name, request: SaveRequest | None = None
) -> StreamingResponse:
    """Check the draft completely and turn it into a saved family, streaming the progress.

    Events: stage (schema, agents, keys, configuration, readiness, tools, workspace, promote), tree, agent, check,
    ready, warning, then one
    `done` ({name, version, bumped, changed}) or one `error`. The draft is deleted on success and
    left as it is on failure. `bump` (patch, minor or major) raises the version: of the saved family
    when one of this name exists and the draft changed it (a patch when `bump` is left out), and
    of the draft's own version on a first save, where leaving `bump` out keeps that version.
    """
    return sse_response(save.save(name, (request or SaveRequest()).bump))
