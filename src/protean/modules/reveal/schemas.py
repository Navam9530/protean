"""Request body for the reveal endpoint."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from protean.core.patterns import ID_PATTERN, Name
from protean.family.folder import Kind


class RevealRequest(BaseModel):
    """A family or draft folder, or one skill or MCP's (kind, agentId, itemId), or one hook
    folder's (kind "hooks", itemId: its cwd)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    scope: Literal["family", "draft"]
    name: Name
    kind: Kind | Literal["hooks"] | None = None
    agent_id: str | None = Field(None, alias="agentId", pattern=ID_PATTERN)
    item_id: str | None = Field(None, alias="itemId", pattern=ID_PATTERN)

    @model_validator(mode="after")
    def _all_or_none(self) -> RevealRequest:
        if self.kind is None:
            if self.agent_id is not None or self.item_id is not None:
                raise ValueError("agentId and itemId need a kind")
        elif self.item_id is None:
            raise ValueError("kind needs an itemId")
        elif (self.kind == "hooks") != (self.agent_id is None):
            raise ValueError("a hook folder has no agentId; skills and MCPs need one")
        return self
