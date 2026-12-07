"""Request and response bodies for filtering the files of a picked folder."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from protean.core.schemas import CamelModel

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
