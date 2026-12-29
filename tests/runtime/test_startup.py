"""Protean starts without loading what only a save or a chat needs."""

import subprocess
import sys


def test_the_mcp_sdk_is_not_loaded_until_a_save_needs_it() -> None:
    # httpx2 is not the SDK: the GitHub calls use it, so it is loaded (and cheap); the SDK is not
    code = "import sys, protean.app; print('mcp' in sys.modules)"
    done = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert done.stdout.split() == ["False"]


def test_the_model_sdks_are_not_loaded_until_a_model_is_asked() -> None:
    code = (
        "import sys, protean.app, protean.providers.generate, protean.providers.history; "
        "print([m for m in ('anthropic', 'openai', 'google.genai') if m in sys.modules])"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert done.stdout.strip() == "[]"
