"""Request and response bodies of the models endpoints. A key (or the tokens of a sign-in) is never part
of a response, except the one `KeyOut` that the eye button asks for."""

from typing import Literal

from pydantic import (
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from protean.core.errors import INVALID_REQUEST, AppError
from protean.core.patterns import CONNECTION_ID_PATTERN
from protean.core.schemas import CamelModel
from protean.models.schemas import (
    ApiKey,
    Connection,
    OAuth,
    Provider,
    check_base_url,
    check_label,
)


class _Body(CamelModel):
    model_config = ConfigDict(extra="forbid")


def _key(value: str) -> str:
    text = value.strip()  # a key pasted with a space or a newline after it still works
    if not text:
        raise ValueError("must not be empty")
    return text


class NewKey(_Body):
    """A key of a provider. `baseUrl` is for an OpenAI-compatible service (Groq, OpenRouter, Ollama)."""

    provider: Provider
    label: str
    key: str
    base_url: str | None = None

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return check_label(v)

    @field_validator("key")
    @classmethod
    def _the_key(cls, v: str) -> str:
        return _key(v)

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, v: str | None) -> str | None:
        return None if v is None else check_base_url(v)

    @model_validator(mode="after")
    def _only_openai(self) -> NewKey:
        if self.base_url is not None and self.provider != "openai":
            raise ValueError("only an OpenAI key has a base URL")
        return self


class Change(_Body):
    """What to change of a connection: what is left out stays. `baseUrl` null takes the address away.
    A sign-in has only its label and `background` (whether runs in the background may use it) to change."""

    label: str | None = None
    key: str | None = None
    base_url: str | None = None
    background: bool | None = None

    @field_validator("label")
    @classmethod
    def _label(cls, v: str | None) -> str | None:
        return None if v is None else check_label(v)

    @field_validator("key")
    @classmethod
    def _the_key(cls, v: str | None) -> str | None:
        return None if v is None else _key(v)

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, v: str | None) -> str | None:
        return None if v is None else check_base_url(v)


class Public(CamelModel):
    """A connection as the UI sees it: what it is, never what it holds."""

    id: str
    provider: Provider
    label: str
    type: Literal["apiKey", "oauth"]
    base_url: str | None = None
    email: str | None = None  # a sign-in: the account
    expires_at: float | None = None  # a sign-in: when its access token ends
    background: bool | None = None  # a sign-in: whether background runs may use it
    ended: bool | None = (
        None  # a sign-in with no tokens: OpenAI would not renew them, or the person signed out
    )
    signed_out: bool | None = None  # a sign-in: ...and it was the person


def public(c: Connection) -> Public:
    cred = c.credential
    if isinstance(cred, ApiKey):
        return Public(
            id=c.id,
            provider=c.provider,
            label=c.label,
            type="apiKey",
            base_url=cred.base_url,
        )
    assert isinstance(cred, OAuth)
    return Public(
        id=c.id,
        provider=c.provider,
        label=c.label,
        type="oauth",
        email=cred.email,
        expires_at=None if cred.ended else cred.expires_at,
        background=cred.background,
        ended=cred.ended,
        signed_out=cred.signed_out,
    )


class ChatgptSignIn(_Body):
    """Start a sign-in with ChatGPT. `connectionId`: sign in again the connection that has that id,
    which keeps it (and what holds its id). `background`: the person agrees that runs in the
    background (jobs, hooks) may use the plan, as OpenAI's terms ask the app to make sure of."""

    label: str | None = None
    background: bool = False
    connection_id: str | None = Field(None, pattern=CONNECTION_ID_PATTERN)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str | None) -> str | None:
        return None if v is None else check_label(v)


class Pasted(_Body):
    """The address the browser ended at."""

    url: str


class KeyOut(CamelModel):
    key: str


class SignedOut(CamelModel):
    """A sign-in after the person signed out: what it is now, and whether OpenAI confirmed that it ended."""

    connection: Public
    revoked: bool


class Removed(CamelModel):
    """The answer to removing a sign-in that OpenAI did not confirm the end of (else there is no body)."""

    revoked: bool


def invalid(exc: ValidationError) -> AppError:
    """A change that makes the connection invalid, said without what was in it."""
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"] if p != "credential")
    message = first["msg"].removeprefix("Value error, ")
    return AppError(422, INVALID_REQUEST, f"{where}: {message}" if where else message)
