from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from protean.core.patterns import Name
from protean.core.sse import sse_response
from protean.modules.publish import push as service
from protean.modules.publish.schemas import ListedOut, PublishForm, PublishRequest

router = APIRouter(prefix="/families", tags=["publish"])


@router.get("/{name}/publish", response_model=PublishForm)
async def publish_form(name: Name) -> PublishForm:
    """The README and license kind the publish form starts from. Nothing else of the family."""
    return service.form(name)


@router.post("/{name}/publish")
async def publish_family(
    name: Name, body: PublishRequest | None = None
) -> StreamingResponse:
    """Push the saved family to the user's own GitHub repo, streaming progress as events.

    Events: stage (check, repo, upload, commit, tag, topics), progress (upload), warning, then
    one `done` ({url, commit, tag, version, listed}) or one `error`. The body carries only the
    README and license the user changed; see PublishRequest.
    """
    return sse_response(service.publish(name, body or PublishRequest()))


@router.delete("/{name}/publish", response_model=ListedOut)
async def unpublish_family(name: Name) -> ListedOut:
    """Unpublish: remove the `agents-marketplace` topic so the repo leaves the marketplace.
    The repo, its history and the local family stay, and publishing again lists it.
    Protean never deletes a repo."""
    await service.unpublish(name)
    return ListedOut(listed=False)
