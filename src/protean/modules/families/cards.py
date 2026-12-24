"""What a family card on the home screen shows. A saved family and a draft show the same things,
so both build their cards here. Nothing of family.json is sent beyond what a card draws."""

from pathlib import Path

from pydantic import Field

from protean.core.schemas import CamelModel
from protean.family import settings as settings_store
from protean.family.folder import kept


class TreeNode(CamelModel):
    """An agent of the picture on a card: its place in the tree and its colour."""

    id: str
    color: str
    sub_agents: list[TreeNode] = Field(default_factory=list, alias="sub-agents")


class CardFields(CamelModel):
    """What a family or draft card shows. Times are ms since the epoch."""

    name: str
    tree: TreeNode
    root_name: str
    description: str  # the root agent's
    family_version: str
    agent_count: int
    size: int  # bytes the family has on disk
    chat_count: int  # phase 2
    updated_at: int  # modified
    accessed_at: int  # phase 2: for now the same as updated_at


class FamilyCard(CardFields):
    """A saved family. With unsaved changes (a draft of it) it shows the draft's picture and
    numbers, which are what opening it shows."""

    published_family_version: str | None = (
        None  # the familyVersion last pushed to GitHub
    )
    listed: bool = False  # the published repo carries the marketplace topic
    can_publish: bool = False  # it is named after the signed-in GitHub user
    unsaved: bool = False


def _count(node: TreeNode) -> int:
    return 1 + sum(_count(child) for child in node.sub_agents)


def _tree(agent: object, stored: dict) -> TreeNode:
    agent = agent if isinstance(agent, dict) else {}
    agent_id = str(agent.get("id", ""))
    return TreeNode(
        id=agent_id,
        color=settings_store.color_of(
            stored.get(agent_id) or settings_store.AgentConfig(), agent_id
        ),
        sub_agents=[
            _tree(child, stored)
            for child in agent.get("sub-agents") or []
            if isinstance(child, dict)
        ],
    )


def _size(folder: Path, family: dict) -> int:
    """Bytes the family has on disk: family.json, prompts, the listed skill, MCP server and hook
    folders (installs and caches included, though they are never published), LICENSE/README.
    A draft's removed items are not counted: they are dropped when it is saved."""
    files = [
        folder / "family.json",
        *folder.glob("prompts/*.md"),
        *kept(folder, family, counted=False),
    ]
    return sum(p.stat().st_size for p in files if p.is_file())


def card_fields(
    scope: settings_store.Scope, folder: Path, family: dict, modified: int
) -> dict:
    """What a family card and a draft card both show, from the folder, family.json, the colours
    this device gave its agents and its modified time."""
    root = family.get("agents")
    root = root if isinstance(root, dict) else {}
    tree = _tree(root, settings_store.read_all(scope, folder.name))
    return {
        "name": folder.name,
        "tree": tree,
        "root_name": str(root.get("name", "")),
        "description": str(root.get("description", "")),
        "family_version": str(family.get("familyVersion", "")),
        "agent_count": _count(tree),
        "size": _size(folder, family),
        "chat_count": 0,  # phase 2
        "updated_at": modified,
        "accessed_at": modified,  # phase 2
    }
