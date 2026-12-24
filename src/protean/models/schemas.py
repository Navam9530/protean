"""What keys/models.json holds: the user's connections to the model providers, one per API key or
sign-in. The file is a JSON array of connections:

    {"id": "5f0c1e0a7b3d4c9e8a21b6d4f3a90c11", "provider": "anthropic", "label": "Work",
     "credential": {"type": "apiKey", "key": "sk-ant-..."}}

An agent's own connection and model name are never kept here: they are this device's runtime settings
for that agent (see `protean.configuration`), not a property of the key. What *is* here is at most one
connection marked `default`, with a `defaultModel` (and optionally a `defaultEffort`): the model an
agent uses when it has none of its own. One provider can have several keys (a work one, a personal
one), and each is its own connection. The id is made by Protean and never changes; the label is what a
person calls it, and is unique within a provider.

A credential is a key (`apiKey`, with an optional `baseUrl` that only an OpenAI key has: an
OpenAI-compatible service such as Groq or Ollama) or a sign-in (`oauth`, only OpenAI's: "Sign in with
ChatGPT"). A sign-in that has ended (OpenAI would not renew it, or the person signed out) keeps what
says which account it is (the client OpenAI made for it, the account's identity, its email) and has no
tokens: signing in again asks for the same client, so it makes no new one. Nothing in this file is ever
put in family.json, in a log or in an error message.
"""

from typing import Annotated, Literal, get_args
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, field_validator, model_validator

from protean.core.patterns import CONNECTION_ID_PATTERN
from protean.core.schemas import CamelModel

Provider = Literal["anthropic", "openai", "google"]
PROVIDERS: tuple[str, ...] = get_args(Provider)
NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google"}
LABEL_MAX = 60


class Strict(CamelModel):
    """A file Protean reads back: a key it does not know is a mistake, not something to carry."""

    model_config = ConfigDict(extra="forbid")


def check_label(value: str) -> str:
    text = value.strip()
    if not 1 <= len(text) <= LABEL_MAX:
        raise ValueError(f"must be 1 to {LABEL_MAX} characters")
    return text


def check_base_url(value: str) -> str:
    """An http or https address with a host, and nothing that is not part of one: no user name or
    password, no query. A trailing slash is dropped."""
    text = value.strip()
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http or https address")
    try:
        parts.port  # noqa: B018  # reading it is the check
    except ValueError:
        raise ValueError("has a port that is not valid") from None
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("must not have a user name, a password, a query or a fragment")
    return text.rstrip("/")


class ApiKey(Strict):
    type: Literal["apiKey"]
    key: str = Field(min_length=1)
    base_url: str | None = (
        None  # OpenAI only: where an OpenAI-compatible service listens
    )

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, v: str | None) -> str | None:
        return None if v is None else check_base_url(v)


class OAuth(Strict):
    type: Literal["oauth"]
    access: str | None = Field(None, min_length=1)  # the tokens: none once it has ended
    refresh: str | None = Field(None, min_length=1)
    expires_at: float = 0  # when `access` ends, in seconds since 1970
    client_id: str = Field(min_length=1)  # the client OpenAI issued for this account
    subject: str | None = (
        None  # the account's identity (its id token's `sub`): who must sign in again
    )
    email: str | None = None  # the account, to show (two accounts can have the same)
    background: bool = False  # the person agreed to background runs on this plan
    ended: bool = (
        False  # no tokens: OpenAI would not renew them, or the person signed out
    )
    signed_out: bool = False  # ...and it was the person

    @model_validator(mode="after")
    def _tokens(self) -> OAuth:
        if not self.ended and (self.access is None or self.refresh is None):
            raise ValueError("a sign-in that has not ended has its tokens")
        if self.signed_out and not self.ended:
            raise ValueError("a sign-in that was signed out has ended")
        return self


Credential = Annotated[ApiKey | OAuth, Field(discriminator="type")]


# Kept in step with configuration.schemas.EFFORTS (models cannot import configuration: it sits
# below it). A connection's own default model needs no catalogue check: effort only matters once an
# agent actually inherits this model, and that is configuration's job, not this one's.
DefaultEffort = Literal["low", "medium", "high", "xhigh", "max"]


class Connection(Strict):
    id: str = Field(pattern=CONNECTION_ID_PATTERN)
    provider: Provider
    label: str
    credential: Credential
    # At most one connection in the file has `default=True` (models/store.py clears any other one
    # when this is set, so the API never has to reject a second default). It is the model an agent
    # uses when it has none of its own; `default_model` is then required.
    default: bool = False
    default_model: str | None = Field(default=None, alias="defaultModel")
    default_effort: DefaultEffort | None = Field(default=None, alias="defaultEffort")

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return check_label(v)

    @field_validator("default_model")
    @classmethod
    def _default_model(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("must not be blank")
        return v

    @model_validator(mode="after")
    def _rules(self) -> Connection:
        if isinstance(self.credential, OAuth) and self.provider != "openai":
            raise ValueError("only OpenAI has a sign-in")
        if (
            isinstance(self.credential, ApiKey)
            and self.credential.base_url is not None
            and self.provider != "openai"
        ):
            raise ValueError("only an OpenAI key has a base URL")
        if self.default and not self.default_model:
            raise ValueError("the default connection needs a default model")
        if not self.default and (self.default_model or self.default_effort):
            raise ValueError(
                "only the default connection has a default model or effort"
            )
        return self
