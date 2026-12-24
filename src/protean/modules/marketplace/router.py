"""Finding families on GitHub, and importing one from there or from this computer."""

from typing import Annotated

from fastapi import APIRouter, Query, Response, UploadFile
from fastapi.responses import StreamingResponse

from protean.core import profile
from protean.core.patterns import ImportId, Owner, Repo, Version
from protean.core.sse import sse_response
from protean.family.validation import archive
from protean.modules.marketplace import importing
from protean.modules.marketplace import search as market
from protean.modules.marketplace.schemas import ImportRequest, RepoDetail, SearchOut

market_router = APIRouter(prefix="/marketplace", tags=["marketplace"])


@market_router.get("/search", response_model=SearchOut)
async def search(
    q: str = "", page: Annotated[int, Query(ge=1, le=50)] = 1
) -> SearchOut:
    """Public repos tagged with the marketplace topic (GitHub allows only the first 1000)."""
    return await market.search(q, page)


@market_router.get("/{owner}/{repo}", response_model=RepoDetail)
async def repo_detail(
    owner: Owner,
    repo: Repo,
    version: Version | None = None,
) -> RepoDetail:
    """Which expected files the repo has, and its README, on the default branch or at the tag
    `version`. Without a version it also lists the repo's tags. Nothing is parsed yet."""
    return await market.detail(owner, repo, version)


imports_router = APIRouter(prefix="/imports", tags=["imports"])


@imports_router.post("/github/{owner}/{repo}")
async def import_from_github(
    owner: Owner, repo: Repo, body: ImportRequest | None = None
) -> StreamingResponse:
    """Download the repo (the default branch, or the tag `version`) into imports/ and validate
    it, streaming progress as events.

    Events: stage, progress, tree, agent, check, warning, then one `done` (the family and its
    prompts) or one `error`. Nothing is saved; the folder waits in imports/ for the next step.
    """
    return sse_response(
        importing.import_repo(owner, repo, body.version if body else None)
    )


@imports_router.post("/upload")
async def import_from_upload(files: list[UploadFile]) -> StreamingResponse:
    """Validate a family folder from the user's computer that is not on GitHub yet.

    Multipart, one `files` part per file, each named by its relative path
    ("my-family/prompts/lead.md"). The family is named <you>_<folder>, after the folder. The
    events and the result are those of a GitHub import.
    """
    named = [(f.filename or "", f.file) for f in files]
    repo = archive.folder_name([name for name, _ in named])
    return sse_response(importing.import_folder(profile.get().owner, repo, named))


@imports_router.delete("/{import_id}", status_code=204)
def discard_import(import_id: ImportId) -> Response:
    """Throw away a finished import that the user did not use (closed the dialog)."""
    importing.discard(import_id)
    return Response(status_code=204)


router = APIRouter()
router.include_router(market_router)
router.include_router(imports_router)
