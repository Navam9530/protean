"""keys/models.json: the connections of the user to the model providers, one per key or sign-in."""

import json

import pytest
from pydantic import ValidationError

from protean import config
from protean.core.errors import AppError
from protean.providers import connections as store
from protean.providers.schemas import ApiKey, Connection, OAuth


def key_of(
    label: str = "Work",
    provider: str = "anthropic",
    key: str = "sk-ant-secret-1",
    **more,
) -> Connection:
    return Connection(
        id=store.new_id(),
        provider=provider,
        label=label,
        credential=ApiKey(type="apiKey", key=key, **more),
    )


def sign_in(label: str = "ChatGPT (me@x.test)") -> Connection:
    return Connection(
        id=store.new_id(),
        provider="openai",
        label=label,
        credential=OAuth(
            type="oauth",
            access="at-secret",
            refresh="rt-secret",
            expires_at=1765731600,
            client_id="client-1",
            email="me@x.test",
        ),
    )


def on_disk() -> list[dict]:
    return json.loads(config.MODELS_FILE.read_text())


# ---- the file ------------------------------------------------------------------------------
def test_no_file_means_no_connections_and_reading_makes_none(home) -> None:
    assert store.connections() == []
    assert not config.MODELS_FILE.exists()


def test_connections_are_kept_in_an_owner_only_array(home) -> None:
    store.add(key_of("Work"))
    store.add(
        key_of(
            "Groq", "openai", "gsk-secret-2", base_url="https://api.groq.com/openai/v1"
        )
    )
    store.add(sign_in())
    saved = on_disk()
    assert isinstance(saved, list) and [c["label"] for c in saved] == [
        "Work",
        "Groq",
        "ChatGPT (me@x.test)",
    ]
    assert saved[0] == {
        "id": saved[0]["id"],
        "provider": "anthropic",
        "label": "Work",
        "default": False,
        "credential": {"type": "apiKey", "key": "sk-ant-secret-1"},  # nothing empty
    }
    assert saved[1]["credential"]["baseUrl"] == "https://api.groq.com/openai/v1"
    assert saved[2]["credential"] == {
        "type": "oauth",
        "access": "at-secret",
        "refresh": "rt-secret",
        "expiresAt": 1765731600,
        "clientId": "client-1",
        "email": "me@x.test",
        "background": False,
        "ended": False,
        "signedOut": False,
    }
    assert oct(config.MODELS_FILE.stat().st_mode & 0o777) == "0o600"
    assert [c.label for c in store.connections()] == [
        "Work",
        "Groq",
        "ChatGPT (me@x.test)",
    ]


def test_an_id_is_32_hex_characters_and_never_repeats(home) -> None:
    ids = {store.new_id() for _ in range(200)}
    assert len(ids) == 200 and all(len(i) == 32 and int(i, 16) >= 0 for i in ids)


def test_removing_the_last_one_leaves_an_empty_array(home) -> None:
    made = store.add(key_of())
    assert store.remove(made.id) == made
    assert on_disk() == [] and store.connections() == []


def test_an_unknown_id_is_a_404(home) -> None:
    store.add(key_of())
    for call in (store.get, store.remove):
        with pytest.raises(AppError) as err:
            call("0" * 32)
        assert (err.value.status_code, err.value.code) == (404, "not_found")
    with pytest.raises(AppError):
        store.replace(key_of("Other"))


# ---- labels ----------------------------------------------------------------------------------
def test_a_label_is_unique_within_a_provider_whatever_the_case(home) -> None:
    store.add(key_of("Work"))
    with pytest.raises(AppError) as err:
        store.add(key_of("work"))
    assert (err.value.status_code, err.value.code) == (409, "already_exists")
    assert "“work”" in err.value.message and "Anthropic" in err.value.message
    store.add(key_of("Work", "openai"))  # another provider: another name space
    assert len(store.connections()) == 2


def test_replacing_keeps_the_place_and_may_keep_its_own_label(home) -> None:
    first, second, third = (store.add(key_of(n)) for n in ("One", "Two", "Three"))
    again = Connection(
        id=second.id,
        provider="anthropic",
        label="Two",
        credential=ApiKey(type="apiKey", key="sk-ant-new"),
    )
    store.replace(again)  # its own label is not a clash
    assert [c.id for c in store.connections()] == [first.id, second.id, third.id]
    assert store.get(second.id).credential.key == "sk-ant-new"
    clash = again.model_copy(update={"label": "three"})
    with pytest.raises(AppError) as err:
        store.replace(clash)
    assert err.value.code == "already_exists"
    assert store.get(second.id).label == "Two"  # nothing changed


# ---- the default model ------------------------------------------------------------------------
def test_making_one_connection_the_default_unsets_it_on_any_other(home) -> None:
    first = store.add(
        key_of("One").model_copy(
            update={"default": True, "default_model": "claude-fable-5-2"}
        )
    )
    second = store.add(key_of("Two"))
    store.replace(
        second.model_copy(update={"default": True, "default_model": "gpt-4o"})
    )
    now_default = store.default_connection()
    assert now_default is not None and now_default.id == second.id
    assert store.get(first.id).default is False
    assert store.get(first.id).default_model is None


def test_the_default_needs_a_default_model() -> None:
    with pytest.raises(ValidationError):
        Connection(
            id=store.new_id(),
            provider="anthropic",
            label="One",
            credential=ApiKey(type="apiKey", key="sk-ant-secret-1"),
            default=True,
        )


# ---- what a connection may hold ----------------------------------------------------------------
def test_a_base_url_is_only_for_an_openai_key_and_is_tidied(home) -> None:
    ok = key_of("Local", "openai", base_url=" http://localhost:11434/v1/ ")
    assert (
        ok.credential.base_url == "http://localhost:11434/v1"
    )  # trimmed, no trailing slash
    with pytest.raises(ValidationError, match="only an OpenAI key has a base URL"):
        key_of("Proxy", "anthropic", base_url="https://proxy.example/v1")
    with pytest.raises(ValidationError, match="only an OpenAI key has a base URL"):
        key_of("Proxy", "google", base_url="https://proxy.example/v1")


@pytest.mark.parametrize(
    "bad",
    [
        "ftp://x.example",
        "localhost:11434",
        "not a url",
        "https://",
        "https://me:pw@x.example/v1",
        "https://x.example/v1?key=1",
        "https://x.example/v1#top",
        "https://x.example:99999/v1",
    ],
)
def test_a_base_url_that_is_not_an_address_is_refused(bad) -> None:
    with pytest.raises(ValidationError):
        ApiKey(type="apiKey", key="k", base_url=bad)


def test_only_openai_has_a_sign_in() -> None:
    sign = sign_in().credential
    with pytest.raises(ValidationError, match="only OpenAI has a sign-in"):
        Connection(id="0" * 32, provider="google", label="G", credential=sign)


def test_labels_ids_and_keys_are_checked() -> None:
    credential = ApiKey(type="apiKey", key="k")
    for label in ("", "   ", "x" * 61):
        with pytest.raises(ValidationError):
            Connection(
                id="0" * 32, provider="openai", label=label, credential=credential
            )
    kept = Connection(
        id="0" * 32, provider="openai", label="  Home  ", credential=credential
    )
    assert kept.label == "Home"
    with pytest.raises(ValidationError):
        Connection(id="not-an-id", provider="openai", label="A", credential=credential)
    with pytest.raises(ValidationError):
        Connection(id="0" * 32, provider="mistral", label="A", credential=credential)
    with pytest.raises(ValidationError):
        ApiKey(type="apiKey", key="")


def test_a_key_this_version_does_not_know_is_refused() -> None:
    raw = {
        "id": "0" * 32,
        "provider": "openai",
        "label": "A",
        "credential": {"type": "apiKey", "key": "k"},
        "note": "hand-written",
    }
    with pytest.raises(ValidationError):
        Connection.model_validate(raw)


# ---- a file that was damaged ---------------------------------------------------------------------
def test_a_file_that_is_not_json_or_not_an_array_is_a_corrupt_file(home) -> None:
    config.MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    for text in ("{not json", '{"id": "x"}', "null"):
        config.MODELS_FILE.write_text(text)
        with pytest.raises(AppError) as err:
            store.connections()
        assert (err.value.status_code, err.value.code) == (500, "corrupt_file"), text


def test_an_entry_that_is_not_valid_is_named_without_what_was_in_it(home) -> None:
    config.MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "id": "0" * 32,
        "provider": "anthropic",
        "label": "A",
        "credential": {"type": "apiKey", "key": "sk-ant-LEAKED", "extra": 1},
    }
    config.MODELS_FILE.write_text(json.dumps([entry]))
    with pytest.raises(AppError) as err:
        store.connections()
    assert err.value.code == "corrupt_file"
    assert "entry 1" in err.value.message and "extra" in err.value.message
    assert "sk-ant-LEAKED" not in err.value.message


# ---- a sign-in that has ended -----------------------------------------------------------------------
def test_a_sign_in_that_ended_keeps_its_account_and_has_no_tokens_on_disk(home) -> None:
    store.add(
        Connection(
            id=store.new_id(),
            provider="openai",
            label="ChatGPT (me@x.test)",
            credential=OAuth(
                type="oauth",
                client_id="client-1",
                subject="user-1",
                email="me@x.test",
                ended=True,
                signed_out=True,
            ),
        )
    )
    assert on_disk()[0]["credential"] == {
        "type": "oauth",
        "expiresAt": 0,
        "clientId": "client-1",
        "subject": "user-1",
        "email": "me@x.test",
        "background": False,
        "ended": True,
        "signedOut": True,
    }
    held = store.connections()[0].credential
    assert isinstance(held, OAuth) and held.access is None and held.refresh is None


@pytest.mark.parametrize(
    ("credential", "said"),
    [
        pytest.param(
            {"type": "oauth", "clientId": "c"},
            "has its tokens",
            id="not ended, no tokens",
        ),
        pytest.param(
            {"type": "oauth", "clientId": "c", "access": "a", "refresh": "r"},
            None,
            id="not ended, tokens: fine",
        ),
        pytest.param(
            {
                "type": "oauth",
                "clientId": "c",
                "access": "a",
                "refresh": "r",
                "signedOut": True,
            },
            "has ended",
            id="signed out but not ended",
        ),
        pytest.param(
            {"type": "oauth", "clientId": "c", "access": "", "refresh": "r"},
            "access",
            id="an empty token",
        ),
    ],
)
def test_what_a_sign_in_must_hold_is_checked_when_the_file_is_read(
    home, credential, said
) -> None:
    config.MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "id": "0" * 32,
        "provider": "openai",
        "label": "A",
        "credential": credential,
    }
    config.MODELS_FILE.write_text(json.dumps([entry]))
    if said is None:
        assert len(store.connections()) == 1
        return
    with pytest.raises(AppError) as err:
        store.connections()
    assert err.value.code == "corrupt_file" and "entry 1" in err.value.message
    assert said in err.value.message
