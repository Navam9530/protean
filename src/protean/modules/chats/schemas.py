from pydantic import Field, field_validator

from protean import config
from protean.core.schemas import CamelModel


class Message(CamelModel):
    text: str = Field(min_length=1, max_length=config.MESSAGE_CHARS)

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class ChatOut(CamelModel):
    id: str
    family: str
    title: str
    created: int
    updated: int


class Sent(CamelModel):
    id: str  # to take it back with, while it waits


class Waiting(CamelModel):
    id: str
    text: str


class Returned(CamelModel):
    queued: list[Waiting]  # messages a stop gave back, for the input box
