"""Request and response bodies of the marketplace and of importing."""

from pydantic import Field

from protean.core.patterns import Version
from protean.core.schemas import CamelModel


class RepoSummary(CamelModel):
    owner: str
    repo: str
    description: str = ""
    stars: int = 0
    license: str | None = None  # SPDX id, None when the repo has none
    pushed_at: int  # epoch milliseconds
    avatar_url: str | None = None


class SearchOut(CamelModel):
    items: list[RepoSummary]
    total: int
    page: int


class Check(CamelModel):
    """A file a family is expected to have."""

    label: str
    ok: bool
    blocking: bool  # without it the repo can't be imported
    message: str  # what is wrong when it is missing


class RepoDetail(CamelModel):
    checks: list[Check]
    mine: bool = False  # the repo belongs to the signed-in GitHub user
    readme: str | None = None
    versions: list[str] = Field(
        default_factory=list
    )  # tag names; only for the default branch


class ImportRequest(CamelModel):
    version: Version | None = None  # a tag; the default branch when left out


class ImportOut(CamelModel):
    import_id: str  # folder under imports/ that holds the downloaded files
    owner: str
    repo: str
