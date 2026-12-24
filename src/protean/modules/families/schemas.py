"""Request and response bodies of families and drafts."""

from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints

from protean.core.patterns import (
    ID_PATTERN,
    IMPORT_ID_PATTERN,
    NAME_PATTERN,
    OWNER_PATTERN,
    REPO_PATTERN,
)
from protean.core.schemas import CamelModel
from protean.family.issue import Issue
from protean.family.settings import AgentConfig
from protean.family.values import Move, Secrets, Stored
from protean.family.version import Bump
from protean.modules.families.cards import CardFields, FamilyCard
from protean.runtime.agent_info import AgentInfo
from protean.runtime.mcp.oauth import SignInStatus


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
    # Where kept values are now, for what was renamed since the last autosave.
    moves: list[Move] = Field(default_factory=list)
    # This device's settings, by agent id: an agent given here is replaced by it (but keeps its
    # colour if none is given), one left out keeps what is stored.
    settings: dict[str, AgentConfig] | None = None


class Uploaded(CamelModel):
    files: int
    issues: list[Issue] = Field(default_factory=list)  # the draft as it is now


Id = Annotated[str, Field(pattern=ID_PATTERN)]  # an agent or a skill


class PromptSectionsRequest(CamelModel):
    """The skills of each agent whose prompt the UI is about to write: skill ids by agent id."""

    skills: dict[Id, list[Id]] = Field(default_factory=dict)


class PromptSections(CamelModel):
    """The blocks of a prompt that need the draft's folders (see family/prompt_sections.py).
    `skills` has the block of each agent asked about: empty when none of its skills can be listed."""

    tools: str
    skills: dict[str, str]


class Defaults(CamelModel):
    """What a runtime setting is while the person has not changed it."""

    compaction_pct: float
    max_active_instances: int
    max_background_instances: int
    bash: bool
    bash_timeout_seconds: int
    tool_budget_pct: float
    mcp_timeout_seconds: int
    summarization_prompt: str


class Editor(CamelModel):
    """The defaults and choices of the editor. A new agent, server or hook is a copy of the ones
    here; the editor only numbers its id so that it is unique."""

    runtime: Defaults
    new_agent: dict[str, Any]
    new_mcp: dict[str, Any]
    new_harness_mcp: dict[str, Any]  # what a server gets when Protean is to run it
    new_hook: dict[str, Any]
    hook_events: list[str]  # in the order a run goes through them


class ConnectionChoice(CamelModel):
    """A connection as an agent chooses it: nothing else of it is needed."""

    id: str
    label: str
    provider: str
    default: bool


class Opened(CamelModel):
    """What a draft and a saved family answer with, besides the family itself."""

    stored: Stored = Field(
        default_factory=Stored
    )  # which names have a value; the values are asked for one entry at a time
    issues: list[Issue] = Field(
        default_factory=list
    )  # what is wrong, or worth fixing, and where
    settings: dict[str, dict[str, Any]] = Field(default_factory=dict)
    agents: dict[str, AgentInfo] = Field(default_factory=dict)
    connections: list[ConnectionChoice] = Field(default_factory=list)
    models: dict[str, list[str]] = Field(default_factory=dict)  # names, by provider
    sign_in: dict[str, dict[str, SignInStatus]] = Field(
        default_factory=dict
    )  # by agent id, then MCP server id
    editor: Editor


class Saved(CamelModel):
    updated_at: int  # ms since the epoch
    issues: list[Issue] = Field(default_factory=list)  # the draft as it is now
    agents: dict[str, AgentInfo] = Field(default_factory=dict)
    sign_in: dict[str, dict[str, SignInStatus]] = Field(default_factory=dict)


class Home(CamelModel):
    """The home screen: saved families, most recently saved first, and the drafts that are not an
    edit of one of them."""

    families: list[FamilyCard]
    drafts: list[CardFields]


class SaveRequest(CamelModel):
    """How to save. The version is raised by the backend when a saved family has changed, and on a
    first save only when asked: `bump` says by how much. Without it a first save keeps the draft's
    version, and an edit of a saved family is a patch."""

    bump: Bump | None = None


class FamilyOut(Opened):
    """The current copy of a family, as the editor shows it: family.json plus each agent's prompt
    text. `updated_at` is there for a draft only, and is what says it is one."""

    name: str
    family: dict[str, Any]
    prompts: dict[str, str]
    updated_at: int | None = (
        None  # send it back as `baseUpdatedAt` with the next autosave
    )
    default_bump: Bump | None = None  # None: a first save keeps its version


MAX_PATHS = (
    200_000  # a node_modules is tens of thousands; far past that is not a real folder
)
MAX_GITIGNORES = 5_000
GitignoreText = Annotated[str, StringConstraints(max_length=200_000)]


class PickedFolder(CamelModel):
    """A folder the user picked in the browser: the relative path of each file (it starts with the
    folder's own name, like the top folder of a zip), and the text of the .gitignore files among
    them, by path."""

    kind: Literal[
        "item", "family"
    ]  # a skill, MCP server or hook folder, or a whole family
    paths: list[str] = Field(max_length=MAX_PATHS)
    gitignores: dict[str, GitignoreText] = Field(
        default_factory=dict, max_length=MAX_GITIGNORES
    )


class Kept(CamelModel):
    keep: list[str]  # the paths worth uploading, in the order they were given
