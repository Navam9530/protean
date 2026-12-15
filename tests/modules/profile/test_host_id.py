"""The id of this installation that OpenAI is told at a ChatGPT sign-in: made when the first one starts,
kept after that, and not part of what the profile shows."""

import json
import uuid

import pytest

from protean import config
from protean.core.storage import write_json_atomic
from protean.identity import profile


def stored() -> dict:
    return json.loads(config.PROFILE_FILE.read_text())


def test_nothing_is_made_before_a_sign_in_starts(client) -> None:
    client.get("/api/profile")
    client.post("/api/profile/skip-github")
    assert "openai_host_id" not in stored()


def test_it_is_made_when_first_asked_and_then_stays(home) -> None:
    first = profile.openai_host_id()
    assert (
        str(uuid.UUID(first)) == first
    )  # a bare UUID: the `urn:uuid:` is added when it is sent
    assert stored() == {"openai_host_id": first}
    profile.reset_cache()  # a restart of the app reads it back
    assert profile.openai_host_id() == first
    assert profile.openai_host_id() == first


def test_it_survives_every_change_of_who_is_signed_in(home) -> None:
    made = profile.openai_host_id()
    profile.skip_github()
    assert stored() == {"source": "hostname", "openai_host_id": made}
    profile.set_github("octo", "https://avatars.example/octo.png")
    assert stored() == {
        "source": "github",
        "github_login": "octo",
        "avatar_url": "https://avatars.example/octo.png",
        "openai_host_id": made,
    }
    profile.clear_github()
    assert stored() == {"source": "hostname", "openai_host_id": made}
    assert profile.openai_host_id() == made


def test_asking_keeps_what_else_the_profile_holds(home) -> None:
    profile.set_github("octo", None)
    made = profile.openai_host_id()
    assert stored()["github_login"] == "octo" and stored()["openai_host_id"] == made
    assert profile.get().owner == "octo"


@pytest.mark.parametrize("bad", ["", "hello", "0b8d0c1e", 42, None, ["x"]])
def test_a_value_that_is_not_a_uuid_is_replaced(home, bad) -> None:
    write_json_atomic(
        config.PROFILE_FILE, {"source": "hostname", "openai_host_id": bad}
    )
    profile.reset_cache()
    made = profile.openai_host_id()
    assert made != bad and str(uuid.UUID(made)) == made
    assert stored() == {"source": "hostname", "openai_host_id": made}


def test_the_profile_does_not_show_it(client) -> None:
    made = profile.openai_host_id()
    shown = client.get("/api/profile")
    assert made not in shown.text and "openai" not in shown.text.lower()
