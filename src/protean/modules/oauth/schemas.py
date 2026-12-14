"""The bodies of the sign-in endpoints."""

from typing import Literal

from pydantic import Field

from protean.core.schemas import CamelModel


class SignInStatus(CamelModel):
    """Where the sign-in to an MCP server stands, from what is kept (the server is not asked):
    `signed-out`, `signed-in` (its token works, or can be renewed) or `expired` (it cannot)."""

    state: Literal["signed-out", "signed-in", "expired"]
    scope: str | None = None
    expires_at: float | None = None  # when the token ends, in seconds since 1970


class Pasted(CamelModel):
    """The address the browser ended at after signing in, pasted by the person."""

    url: str = Field(min_length=1, max_length=8192)
