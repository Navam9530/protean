"""Whether a change fits: the size limits of a family (one definition for every way files get in:
import, uploads, autosave, publish), and the free disk space of this machine.
"""

import shutil
from pathlib import Path

from protean import config
from protean.core.errors import NO_SPACE, TOO_LARGE, AppError


def check_limits(file_count: int, total_bytes: int) -> None:
    """Raises TOO_LARGE when a family has too many files or too many bytes."""
    if file_count > config.MAX_FILES:
        raise AppError(413, TOO_LARGE, f"Too many files (limit {config.MAX_FILES}).")
    if total_bytes > config.MAX_UNZIPPED_BYTES:
        mb = config.MAX_UNZIPPED_BYTES // 1_000_000
        raise AppError(413, TOO_LARGE, f"The family is larger than {mb} MB.")


MARGIN = 10_000_000  # keep some room beyond the family itself


def check_space(where: Path, needed: int) -> None:
    """Raises NO_SPACE when `where` has less free disk than `needed` bytes (plus a margin)."""
    free = shutil.disk_usage(where).free
    if free < needed + MARGIN:
        raise AppError(
            507,
            NO_SPACE,
            f"Not enough free disk space: {needed // 1_000_000 + 1} MB is needed "
            f"and {free // 1_000_000} MB is free.",
        )
