"""The models each provider offers, and what is known about them: catalogue.json, shipped with Protean.

It is built with scripts/update_catalogue.py, a page where the models of models.dev are reviewed and
saved, so it is only as good as that review. It lists chat models, newest first.
A model name that is not in it is not an error: it is a name nothing is known about, so nothing can
be checked.

    {"anthropic": {"name": "Anthropic", "models": {"claude-fable-5-2": {
        "name": "Claude Fable 5.2", "tools": true, "reasoning": true,
        "modalities": {"input": ["text", "image", "pdf"], "output": ["text"]},
        "limit": {"context": 1000000, "output": 128000},
        "cost": {"input": 8, "output": 40, "cacheRead": 0.2, "cacheWrite": 10},
        "released": "2026-11-09"}}}}

`limit` is in tokens (`input` only where a model has a limit of its own for it), `cost` in US dollars
per million tokens (the base price: no long-context tiers), `deprecated` and `preferred` are there only when true. `preferred` marks the one model
of a provider that a connection gets when it is made the default.
"""

from functools import cache
from importlib.resources import files

from pydantic import RootModel

from protean.providers.schemas import Strict


class Modalities(Strict):
    input: list[str]  # text, image, pdf, audio, video
    output: list[str]


class Limit(Strict):
    context: int
    input: int | None = None
    output: int


class Cost(Strict):
    input: float | None = None
    output: float | None = None
    cache_read: float | None = None
    cache_write: float | None = None


class Model(Strict):
    name: str
    tools: bool  # it can call tools
    reasoning: bool
    modalities: Modalities
    limit: Limit
    cost: Cost | None = None
    released: str | None = None
    deprecated: bool = False
    preferred: bool = False


class Provider(Strict):
    name: str
    models: dict[str, Model]


class Catalogue(RootModel[dict[str, Provider]]):
    """The providers by id, each with its models by the name an API takes."""


@cache
def load() -> Catalogue:
    text = (files("protean") / "catalogue.json").read_text(encoding="utf-8")
    return Catalogue.model_validate_json(text)


def find(provider: str, model: str) -> Model | None:
    """What is known about a model, or None for a name the catalogue does not list."""
    found = load().root.get(provider)
    return found.models.get(model) if found else None


def suggestions(provider: str) -> list[tuple[str, Model]]:
    """The models worth offering for a provider, newest first: not the deprecated ones."""
    found = load().root.get(provider)
    if not found:
        return []
    return [(mid, m) for mid, m in found.models.items() if not m.deprecated]


def names(provider: str) -> list[str]:
    """The model names to suggest for a provider."""
    return [mid for mid, _ in suggestions(provider)]


def preferred(provider: str) -> str | None:
    """The model a connection of this provider gets when it is made the default."""
    return next((mid for mid, m in suggestions(provider) if m.preferred), None)


def is_deprecated(provider: str, model: str) -> bool:
    """False for a name the catalogue does not list: nothing is known about it."""
    found = find(provider, model)
    return found is not None and found.deprecated
