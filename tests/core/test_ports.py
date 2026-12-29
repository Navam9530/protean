import socket

from protean import config
from protean.core import ports


def test_bind_falls_back_to_next_port_when_taken(monkeypatch) -> None:
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))  # occupy any free port
    busy = taken.getsockname()[1]
    monkeypatch.setattr(config, "PORT", busy)
    sock = ports.bind_free()
    try:
        assert sock is not None
        assert sock.getsockname()[1] != busy
        assert busy < sock.getsockname()[1] < busy + config.PORT_TRIES
    finally:
        taken.close()
        if sock:
            sock.close()


def test_bind_gives_up_when_every_port_is_taken(monkeypatch) -> None:
    held = []
    first = socket.socket()
    first.bind(("127.0.0.1", 0))
    held.append(first)
    base = first.getsockname()[1]
    monkeypatch.setattr(config, "PORT", base)
    monkeypatch.setattr(config, "PORT_TRIES", 1)  # only the one port we hold
    try:
        assert ports.bind_free() is None
    finally:
        first.close()
