"""Request and response bodies for the draft and family endpoints."""

from typing import Annotated, Any, Literal

from pydantic import Field

from protean.core.patterns import (
    ID_PATTERN,
    IMPORT_ID_PATTERN,
    NAME_PATTERN,
    OWNER_PATTERN,
    REPO_PATTERN,
)
from protean.core.schemas import CamelModel
from protean.family.card import CardFields
from protean.family.issue import Issue
from protean.family.values import Secrets, Stored
from protean.family.version import Bump


class Blank(CamelModel):
    """A new, empty family named <you>_<repo>."""

    kind: Literal["blank"]
    repo: str = Field(pattern=REPO_PATTERN)


class FromFamily(CamelModel):
    """An editable copy of a saved family."""

    kind: Literal["family"]
    name: str = Field(pattern=NAME_PATTERN)


class FromImport(CamelModel):
    """A finished import, named after the repo it came from."""

    kind: Literal["import"]
    import_id: str = Field(pattern=IMPORT_ID_PATTERN)
    owner: str = Field(pattern=OWNER_PATTERN)
    repo: str = Field(pattern=REPO_PATTERN)


DraftSource = Annotated[Blank | FromFamily | FromImport, Field(discriminator="kind")]


class DraftDoc(CamelModel):
    """The whole draft as the UI edits it: family.json plus each agent's prompt text."""

    family: dict[str, Any]
    prompts: dict[str, str] = Field(default_factory=dict)


class DraftEdit(DraftDoc):
    """An autosave. `base_updated_at` is the `updatedAt` this edit started from; when the draft
    has changed since (another tab), the save is refused instead of overwriting it."""

    base_updated_at: int | None = None
    # The values the editor knows (typed, or asked for with the eye button), of MCP headers and
    # env vars, skill and hook env vars. A name given with a value is set, one given empty is
    # cleared, one not given keeps what is stored. A name family.json no longer lists loses its
    # value either way.
    secrets: Secrets | None = None


class Uploaded(CamelModel):
    files: int


Id = Annotated[str, Field(pattern=ID_PATTERN)]  # an agent or a skill


class PromptSectionsRequest(CamelModel):
    """The skills of each agent whose prompt the UI is about to write: skill ids by agent id."""

    skills: dict[Id, list[Id]] = Field(default_factory=dict)


class PromptSections(CamelModel):
    """The blocks of a prompt that need the draft's folders (see family/prompt_sections.py).
    `skills` has the block of each agent asked about: empty when none of its skills can be listed."""

    tools: str
    skills: dict[str, str]


class DraftOut(DraftDoc):
    name: str
    updated_at: int  # send it back as `baseUpdatedAt` with the next autosave
    stored: Stored = Field(
        default_factory=Stored
    )  # which names have a value; the values are asked for one entry at a time
    issues: list[Issue] = Field(
        default_factory=list
    )  # what is wrong, or worth fixing, and where


class Saved(CamelModel):
    updated_at: int  # ms since the epoch
    issues: list[Issue] = Field(default_factory=list)  # the draft as it is now


class DraftSummary(CardFields):
    editing: (
        bool  # a saved family with this name exists: these are unsaved changes to it
    )


class SaveRequest(CamelModel):
    """How to save. The version is raised by the backend when a saved family has changed, and on a
    first save only when asked: `bump` says by how much. Without it a first save keeps the draft's
    version, and an edit of a saved family is a patch."""

    bump: Bump | None = None
