import os
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

# Must be set before protean is imported: config reads these once at import.
os.environ["PROTEAN_HOME"] = tempfile.mkdtemp(prefix="protean-test-")
os.environ["PROTEAN_NO_BROWSER"] = "1"

import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
from helpers import free_port, small_catalogue

from protean import config
from protean.app import create_app
from protean.core import profile
from protean.github import tokens as github_tokens
from protean.providers import catalogue, token_count


@pytest.fixture(autouse=True)
def no_token_counting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A save asks the model's provider how large the tool definitions are: in tests nothing may
    leave the machine, so the provider cannot be reached and the size is estimated."""

    async def unreachable(*_) -> dict:
        raise httpx2.ConnectError("no network in tests")

    monkeypatch.setattr(token_count, "_ask", unreachable)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty workspace for each test (never the real ~/.protean)."""
    shutil.rmtree(config.HOME, ignore_errors=True)
    monkeypatch.setattr(config, "GITHUB_MIN_POLL_INTERVAL", 0.01)
    profile.reset_cache()  # the in-memory copies belong to the previous test's home
    github_tokens.reset_cache()
    return config.HOME


@pytest.fixture
def client(home: Path) -> Iterator[TestClient]:
    with TestClient(create_app(), base_url="http://localhost") as c:
        yield c


@pytest.fixture
def live(home: Path) -> Iterator[str]:
    """The app on a real port, for a stream that must be read while it goes on (a sign-in)."""
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the app did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


@pytest.fixture(autouse=True)
def fixed_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped catalogue.json changes with every release: tests have their own."""
    made = small_catalogue()
    monkeypatch.setattr(catalogue, "load", lambda: made)
