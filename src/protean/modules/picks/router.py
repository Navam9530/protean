from fastapi import APIRouter

from protean.modules.picks import service
from protean.modules.picks.schemas import Kept, PickedFolder

router = APIRouter(prefix="/picks", tags=["picks"])


@router.post("/filter", response_model=Kept)
async def filter_picked(picked: PickedFolder) -> Kept:
    """Which files of a picked folder to upload: not what its .gitignore files or the built-in
    list leave out. Only paths and .gitignore texts come in, so nothing is stored.

    422 for a path that could point outside the folder.
    """
    return service.keep(picked)
