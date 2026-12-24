from pathlib import Path

from fastapi import APIRouter, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from protean.core.patterns import Name
from protean.family.folder import current
from protean.modules.families import drafts, export
from protean.modules.families import saved as store
from protean.modules.families.schemas import FamilyOut, Home

router = APIRouter(prefix="/families", tags=["families"])


# the fields of a card that come from the draft when a saved family has unsaved changes
_OF_THE_DRAFT = (
    "tree",
    "root_name",
    "description",
    "agent_count",
    "size",
    "chat_count",
    "updated_at",
    "accessed_at",
)


@router.get("", response_model=Home)
async def home() -> Home:
    """Saved families and drafts. A draft that edits a saved family is shown on its card."""
    editing = {card.name: card for card in drafts.cards()}
    families = []
    for card in store.cards():
        if draft := editing.pop(card.name, None):
            changes = {field: getattr(draft, field) for field in _OF_THE_DRAFT}
            card = card.model_copy(update={**changes, "unsaved": True})
        families.append(card)
    return Home(families=families, drafts=list(editing.values()))


@router.get("/{name}", response_model=FamilyOut)
async def open_family(name: Name) -> FamilyOut:
    """The current copy: the draft when there is one, else the saved family."""
    return drafts.read(name) if current(name) == "draft" else store.read(name)


@router.get("/{name}/export")
async def export_family(name: Name) -> FileResponse:
    """The saved family folder as a zip download."""
    zipped = export.build(name)
    return FileResponse(
        zipped,
        media_type="application/zip",
        filename=f"{name}.zip",
        background=BackgroundTask(Path.unlink, zipped, missing_ok=True),
    )


@router.delete("/{name}", status_code=204)
async def delete_family(name: Name) -> Response:
    """Remove the saved family from this machine only (there is no unpublish)."""
    store.delete(name)
    return Response(status_code=204)
