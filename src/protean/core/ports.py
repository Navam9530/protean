"""Pick the port to serve on."""

import os
import socket

from protean import config


def free_port() -> int:
    """A port on this machine that nothing listens on now, for a server that is about to start."""
    with socket.socket() as sock:
        sock.bind((config.HOST, 0))
        return sock.getsockname()[1]


def bind_free() -> socket.socket | None:
    """Bind the first free port. The caller hands the open socket to uvicorn, so nothing can
    grab the port in between."""
    for port in range(config.PORT, config.PORT + config.PORT_TRIES):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":  # on Windows this flag would let two servers share a port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((config.HOST, port))
        except OSError:
            sock.close()
            continue
        return sock
    return None
