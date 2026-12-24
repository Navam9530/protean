"""scripts/update_catalogue.py, against a made-up models.dev (nothing is fetched): what it offers from
models.dev, and what Save writes. The page itself runs in the browser."""

import importlib.util
import json
from pathlib import Path

import pytest

from protean.providers.catalogue import Catalogue

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "update_catalogue.py"


@pytest.fixture
def script():
    spec = importlib.util.spec_from_file_location("update_catalogue", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def entry(name: str, released: str, **more) -> dict:
    return {
        "name": name,
        "tool_call": True,
        "reasoning": False,
        "modalities": {"input": ["text", "image"], "output": ["text"]},
        "limit": {"context": 1000, "output": 100},
        "cost": {"input": 1, "output": 2, "cache_read": 0.1, "cache_write": 1.25},
        "release_date": released,
        **more,
    }


SOURCE = {
    "anthropic": {
        "name": "Anthropic",
        "models": {
            "old": entry("Old", "2025-01-01", status="deprecated"),
            "new": entry("New", "2026-02-01"),
            "same-day-b": entry("Same b", "2026-01-01"),
            "same-day-a": entry("Same a", "2026-01-01"),
            "vectors": entry("Vectors", "2026-03-01", type="embedding"),
            "talker": entry("Talker", "2026-03-01", type="speech"),
        },
    },
    "openai": {
        "name": "OpenAI",
        "models": {
            "chat": entry("Chat", "2026-01-01", type="chat"),
            "bare": {"name": "Bare", "limit": {"context": 5, "output": 1}},
        },
    },
    "google": {
        "name": "Google",
        "models": {
            # untyped, no tools, audio out: models.dev does not say it is not a chat model, so the
            # script keeps it. Taking it out is the reviewer's job, in the file.
            "music": {
                **entry("Music", "2026-01-01"),
                "tool_call": False,
                "modalities": {"input": ["text"], "output": ["text", "audio"]},
            },
        },
    },
    "mistral": {"name": "Not supported", "models": {"x": entry("X", "2026-01-01")}},
}


def test_a_model_is_written_as_the_catalogue_has_it(script) -> None:
    assert script.model(SOURCE["anthropic"]["models"]["old"]) == {
        "name": "Old",
        "tools": True,
        "reasoning": False,
        "modalities": {"input": ["text", "image"], "output": ["text"]},
        "limit": {"context": 1000, "output": 100},
        "cost": {"input": 1, "output": 2, "cacheRead": 0.1, "cacheWrite": 1.25},
        "released": "2025-01-01",
        "deprecated": True,
    }


def test_what_models_dev_leaves_out_is_left_out(script) -> None:
    bare = script.model(SOURCE["openai"]["models"]["bare"])
    assert bare == {
        "name": "Bare",
        "tools": False,
        "reasoning": False,
        "modalities": {"input": [], "output": []},
        "limit": {"context": 5, "output": 1},
    }  # no cost, no date, no deprecated


def test_the_chat_models_of_the_three_providers_are_offered(script) -> None:
    offered = script.offered(SOURCE)
    assert list(offered) == ["anthropic", "openai", "google"]  # no mistral
    assert set(offered["anthropic"]["models"]) == {
        "new",
        "same-day-a",
        "same-day-b",
        "old",
    }  # no embedding or speech model
    assert "music" in offered["google"]["models"]  # no rule about it: you decide


def chosen(script) -> dict:
    """The offered models with one preferred of each provider, as the page sends them."""
    catalogue = script.offered(SOURCE)
    for provider, mid in (
        ("anthropic", "new"),
        ("openai", "chat"),
        ("google", "music"),
    ):
        catalogue[provider]["models"][mid]["preferred"] = True
    return catalogue


def test_save_writes_what_it_is_given_newest_first(
    script, monkeypatch, tmp_path
) -> None:
    out = tmp_path / "catalogue.json"
    monkeypatch.setattr(script, "OUT", out)
    sent = chosen(script)
    sent["openai"]["models"]["chat"]["deprecated"] = False
    script.save(sent)
    written = json.loads(out.read_text())
    assert list(written["anthropic"]["models"]) == [
        "new",
        "same-day-a",
        "same-day-b",
        "old",
    ]
    assert written["anthropic"]["models"]["new"]["preferred"] is True
    assert "deprecated" not in written["openai"]["models"]["chat"]  # only when true
    assert out.read_text().endswith("}\n")
    Catalogue.model_validate(written)  # and the loader accepts what the script writes
    assert script.current() == written


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda c: c["openai"]["models"]["chat"].pop("preferred"), "exactly one"),
        (lambda c: c["openai"]["models"]["bare"].update(preferred=True), "exactly one"),
        (lambda c: c["openai"]["models"]["chat"].update(deprecated=True), "deprecated"),
        (lambda c: c["openai"]["models"]["chat"].update(limit={}), "context"),
        (lambda c: c.pop("google"), "providers"),
    ],
)
def test_save_refuses_and_leaves_the_file(
    script, monkeypatch, tmp_path, change, why
) -> None:
    out = tmp_path / "catalogue.json"
    monkeypatch.setattr(script, "OUT", out)
    sent = chosen(script)
    change(sent)
    with pytest.raises(ValueError, match=why):
        script.save(sent)
    assert not out.exists()
