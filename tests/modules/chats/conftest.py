import json
from pathlib import Path

import pytest
from chat_fake import FAMILY
from fastapi.testclient import TestClient
from helpers import add_default_model
from helpers import family as family_doc
from provider_fake import Scripted

from protean import config
from protean.runtime import loop


@pytest.fixture
def family(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A saved family of one agent with a default model; commands run in a home of the test's
    own."""
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    folder = config.FAMILIES_DIR / FAMILY
    (folder / "prompts").mkdir(parents=True)
    doc = family_doc()
    doc["agents"]["sub-agents"] = []
    (folder / "family.json").write_text(json.dumps(doc))
    (folder / "prompts" / "lead.md").write_text("You lead.\n")
    add_default_model()
    return folder


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Scripted:
    """The model every chat of the test talks to; give it its tries with `model.tries += ...`."""
    scripted = Scripted()
    monkeypatch.setattr(loop, "adapter_for", lambda _: scripted)
    return scripted
