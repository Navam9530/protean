"""Protean starts without loading what only a save with servers needs."""

import subprocess
import sys


def test_the_mcp_sdk_is_not_loaded_until_a_save_needs_it() -> None:
    code = (
        "import sys, protean.app; print('mcp' in sys.modules, 'httpx2' in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert done.stdout.split() == ["False", "False"]
