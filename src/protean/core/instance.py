"""One Protean per user: a lock file held while it runs, which says on what port, so that a
second launch, whatever its port or workspace, opens the running one instead."""

import os
from typing import IO

from protean import config

if os.name == "nt":
    import msvcrt

    def _lock(handle: IO[str]) -> None:
        handle.seek(1024)  # past what is read: Windows locks forbid reading too
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _lock(handle: IO[str]) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def acquire() -> IO[str] | None:
    """The lock, held for as long as the file returned stays open (the system lets it go when the
    process ends, however it ends), or None when another Protean holds it."""
    config.LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    handle = open(config.LOCK_FILE, "a+", encoding="utf-8")  # noqa: SIM115 - kept open
    try:
        _lock(handle)
    except OSError:
        handle.close()
        return None
    handle.truncate(0)  # the port of an earlier run
    return handle


def publish(handle: IO[str], port: int) -> None:
    """Say where the Protean holding `handle` listens."""
    handle.truncate(0)
    handle.write(str(port))
    handle.flush()


def running_port() -> int | None:
    try:
        return int(config.LOCK_FILE.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
