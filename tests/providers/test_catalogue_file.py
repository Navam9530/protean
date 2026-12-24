"""catalogue.json, the file shipped with Protean: it is valid, and the loader reads it as it should."""

import json
from importlib.resources import files

import pytest
from pydantic import ValidationError

from protean.providers import catalogue
from protean.providers.catalogue import Catalogue
from protean.providers.schemas import PROVIDERS


@pytest.fixture(autouse=True)
def fixed_catalogue() -> None:
    """These tests read the shipped file."""


@pytest.fixture
def shipped() -> Catalogue:
    catalogue.load.cache_clear()
    return catalogue.load()


def test_the_shipped_file_is_valid_and_has_the_three_providers(shipped) -> None:
    assert set(shipped.root) == set(PROVIDERS)
    for pid, provider in shipped.root.items():
        assert provider.name and len(provider.models) >= 5, pid


def test_models_are_listed_newest_first(shipped) -> None:
    for pid, provider in shipped.root.items():
        dates = [m.released or "" for m in provider.models.values()]
        assert dates == sorted(dates, reverse=True), pid


def test_every_model_has_what_the_loop_will_need(shipped) -> None:
    for pid, provider in shipped.root.items():
        for mid, m in provider.models.items():
            assert m.name and m.limit.context > 0 and m.limit.output > 0, (pid, mid)
            assert "text" in m.modalities.input and "text" in m.modalities.output, (
                pid,
                mid,
            )


def test_the_file_has_only_the_providers_at_its_root_and_no_type(shipped) -> None:
    raw = json.loads((files("protean") / "catalogue.json").read_text(encoding="utf-8"))
    assert set(raw) == set(PROVIDERS)  # no source, no date
    for provider in raw.values():
        assert set(provider) == {"name", "models"}
        for model in provider["models"].values():
            assert "type" not in model  # only chat models are listed


def test_suggestions_leave_out_the_deprecated_ones_and_keep_the_order(shipped) -> None:
    for pid, provider in shipped.root.items():
        offered = [mid for mid, _ in catalogue.suggestions(pid)]
        everything = list(provider.models)
        assert offered and set(offered) <= set(everything)
        assert not any(provider.models[mid].deprecated for mid in offered)
        assert offered == [mid for mid in everything if mid in offered]
    assert catalogue.suggestions("mistral") == []


def test_find_knows_a_listed_model_and_nothing_about_another(shipped) -> None:
    mid, model = catalogue.suggestions("anthropic")[0]
    assert catalogue.find("anthropic", mid) == model
    assert catalogue.find("anthropic", "a-model-that-does-not-exist") is None
    assert catalogue.find("mistral", mid) is None


def test_a_catalogue_with_a_key_it_does_not_know_is_refused() -> None:
    model = {
        "name": "M",
        "tools": True,
        "reasoning": False,
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 10, "output": 5},
    }
    good = {"p": {"name": "P", "models": {"m": model}}}
    Catalogue.model_validate(good)
    for bad in (
        {"p": {"name": "P", "models": {"m": {**model, "type": "chat"}}}},
        {"p": {"name": "P", "models": {"m": {**model, "limit": {"context": 10}}}}},
        {"p": {"name": "P", "source": "x", "models": {"m": model}}},
    ):
        with pytest.raises(ValidationError):
            Catalogue.model_validate(bad)


def test_a_provider_has_at_most_one_preferred_model_and_it_is_not_deprecated(
    shipped,
) -> None:
    for pid, provider in shipped.root.items():
        chosen = [m for m in provider.models.values() if m.preferred]
        assert len(chosen) <= 1 and not any(m.deprecated for m in chosen), pid
