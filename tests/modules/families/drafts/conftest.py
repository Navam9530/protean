import pytest
from helpers import add_default_model

from protean.runtime import shell
from protean.runtime.mcp import client as mcp


@pytest.fixture(autouse=True)
def default_model(home) -> None:
    """These tests are about saving, not about runtime settings: a default model is already
    there, so a save is never blocked on it."""
    add_default_model()


@pytest.fixture(autouse=True)
def no_real_servers_or_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are about saving, and their families name servers and commands that do not
    exist (https://jira.example/mcp, python3 run.py). The readiness stage still runs, but its
    checks pass: nothing is started and nothing reaches the network. tests/runtime/ checks them
    for real."""

    async def answers(*_, **__) -> mcp.Probed:
        return mcp.Probed("legacy 2025-06-18", None, None)

    monkeypatch.setattr(mcp, "probe", answers)
    monkeypatch.setattr(shell, "check", lambda *_: None)
