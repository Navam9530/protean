import pytest
from helpers import add_default_model


@pytest.fixture(autouse=True)
def default_model(home) -> None:
    """These tests are about publishing, not about protean.configuration: a default model is
    already there, so a save is never blocked on it."""
    add_default_model()
