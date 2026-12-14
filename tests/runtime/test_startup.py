"""Protean starts without loading what only a save with servers needs."""

import subprocess
import sys


def test_the_mcp_sdk_is_not_loaded_until_a_save_needs_it() -> None:
    # httpx2 is not the SDK: the GitHub calls use it, so it is loaded (and cheap); the SDK is not
    code = "import sys, protean.app; print('mcp' in sys.modules)"
    done = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert done.stdout.split() == ["False"]
