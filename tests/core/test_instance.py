import webbrowser
from pathlib import Path

import pytest

from protean import app, config
from protean.core import instance, ports


@pytest.fixture(autouse=True)
def lock_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "LOCK_FILE", tmp_path / "protean.lock")


def test_one_protean_holds_the_lock_and_says_where_it_listens() -> None:
    first = instance.acquire()
    assert first is not None and instance.acquire() is None
    instance.publish(first, 9530)
    assert instance.running_port() == 9530

    first.close()  # as when its process ends
    again = instance.acquire()
    assert again is not None and instance.running_port() is None
    again.close()


def test_a_second_launch_opens_the_running_one(
    home, monkeypatch: pytest.MonkeyPatch
) -> None:
    holding = instance.acquire()
    assert holding is not None
    instance.publish(holding, 9555)
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(config, "OPEN_BROWSER", True)
    monkeypatch.setattr(ports, "bind_free", lambda: pytest.fail("it must not serve"))

    app.main()
    assert opened == ["http://localhost:9555"]
    holding.close()
