"""The models endpoints: the keys and sign-ins of the user. A key is never in an
answer (but the one the eye button asks for) and never in a log."""

import json
import logging

import pytest

from protean import config
from protean.providers import connections as store
from protean.providers.schemas import Connection, OAuth

URL = "/api/models"
SECRET = "sk-ant-api03-SECRET-ONE"


def add(client, label="Work", provider="anthropic", key=SECRET, **more):
    return client.post(
        URL, json={"provider": provider, "label": label, "key": key, **more}
    )


def sign_in(label="ChatGPT (me@x.test)") -> Connection:
    return store.add(
        Connection(
            id=store.new_id(),
            provider="openai",
            label=label,
            credential=OAuth(
                type="oauth",
                access="at-SECRET",
                refresh="rt-SECRET",
                expires_at=1765731600,
                client_id="client-1",
                email="me@x.test",
            ),
        )
    )


# ---- adding and listing --------------------------------------------------------------------------
def test_there_are_no_keys_at_first(client) -> None:
    assert client.get(URL).json()["connections"] == []


def test_a_key_is_added_and_the_answer_does_not_hold_it(client, home) -> None:
    r = add(client)
    assert r.status_code == 201, r.text
    made = r.json()
    assert len(made["id"]) == 32
    assert made == {
        "id": made["id"],
        "provider": "anthropic",
        "label": "Work",
        "type": "apiKey",
        "default": False,
    }
    assert SECRET not in r.text
    assert json.loads(config.MODELS_FILE.read_text())[0]["credential"]["key"] == SECRET
    assert oct(config.MODELS_FILE.stat().st_mode & 0o777) == "0o600"
    assert oct(config.KEYS_DIR.stat().st_mode & 0o777) == "0o700"


def test_the_list_is_in_the_order_they_were_made_and_holds_no_key(client) -> None:
    add(client, "Work")
    add(client, "Personal", key="sk-ant-api03-SECRET-TWO")
    sign_in()
    listed = client.get(URL)
    assert [c["label"] for c in listed.json()["connections"]] == [
        "Work",
        "Personal",
        "ChatGPT (me@x.test)",
    ]
    assert listed.json()["connections"][2] == {
        "id": listed.json()["connections"][2]["id"],
        "provider": "openai",
        "label": "ChatGPT (me@x.test)",
        "type": "oauth",
        "email": "me@x.test",
        "expiresAt": 1765731600,
        "background": False,
        "ended": False,
        "signedOut": False,
        "default": False,
    }
    for secret in ("SECRET-ONE", "SECRET-TWO", "at-SECRET", "rt-SECRET"):
        assert secret not in listed.text


def test_a_pasted_key_loses_the_space_around_it(client) -> None:
    made = add(client, key="  sk-ant-api03-PASTED\n").json()
    assert client.post(f"{URL}/{made['id']}/key").json() == {
        "key": "sk-ant-api03-PASTED"
    }


def test_an_openai_key_may_have_a_base_url(client) -> None:
    r = add(
        client,
        "Groq",
        "openai",
        "gsk-SECRET",
        baseUrl="https://api.groq.com/openai/v1/",
    )
    assert r.status_code == 201, r.text
    assert r.json()["baseUrl"] == "https://api.groq.com/openai/v1"
    assert "gsk-SECRET" not in r.text


def test_a_base_url_on_another_provider_is_refused(client) -> None:
    r = add(client, "Proxy", "anthropic", baseUrl="https://proxy.example/v1")
    assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_request")
    assert "only an OpenAI key has a base URL" in r.json()["error"]["message"]
    assert client.get(URL).json()["connections"] == []


def test_the_same_label_twice_for_one_provider_is_a_409(client) -> None:
    assert add(client, "Work").status_code == 201
    r = add(client, "WORK")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "already_exists")
    assert add(client, "Work", "openai").status_code == 201  # another provider
    assert len(client.get(URL).json()["connections"]) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"provider": "mistral", "label": "A", "key": "k"},
        {"provider": "openai", "label": "", "key": "k"},
        {"provider": "openai", "label": "x" * 61, "key": "k"},
        {"provider": "openai", "label": "A", "key": "   "},
        {"provider": "openai", "label": "A", "key": "k", "baseUrl": "not a url"},
        {"provider": "openai", "label": "A", "key": "k", "type": "oauth"},
        {"provider": "openai", "label": "A"},
    ],
)
def test_a_request_that_is_not_right_is_a_422(client, body) -> None:
    r = client.post(URL, json=body)
    assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_request")
    assert client.get(URL).json()["connections"] == []


# ---- changing and removing -------------------------------------------------------------------------
def test_a_key_is_renamed_replaced_and_given_an_address(client) -> None:
    made = add(client, "Work", "openai").json()
    one = f"{URL}/{made['id']}"
    r = client.patch(one, json={"label": "Office"})
    assert r.status_code == 200 and r.json()[0]["label"] == "Office"
    assert client.post(f"{one}/key").json() == {"key": SECRET}  # the key stayed
    r = client.patch(
        one, json={"key": "sk-new-SECRET", "baseUrl": "http://localhost:11434/v1"}
    )
    assert (
        r.json()[0]["baseUrl"] == "http://localhost:11434/v1"
        and "sk-new-SECRET" not in r.text
    )
    assert client.post(f"{one}/key").json() == {"key": "sk-new-SECRET"}
    assert (
        client.patch(one, json={"baseUrl": None}).json()[0].get("baseUrl") is None
    )  # taken away
    assert "baseUrl" not in json.loads(config.MODELS_FILE.read_text())[0]["credential"]
    assert client.patch(one, json={}).status_code == 200  # nothing to change


def test_a_change_that_makes_it_wrong_is_refused_and_changes_nothing(client) -> None:
    other = add(client, "Other").json()
    made = add(client, "Work").json()
    one = f"{URL}/{made['id']}"
    r = client.patch(one, json={"label": "other"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "already_exists")
    r = client.patch(one, json={"baseUrl": "https://proxy.example/v1"})  # anthropic
    assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_request")
    assert "only an OpenAI key has a base URL" in r.json()["error"]["message"]
    assert SECRET not in r.text
    assert client.patch(one, json={"key": " "}).status_code == 422
    assert [c["label"] for c in client.get(URL).json()["connections"]] == [
        "Other",
        "Work",
    ]
    assert other["id"] != made["id"]


def test_a_sign_in_can_be_renamed_and_nothing_else(client) -> None:
    signed = sign_in()
    one = f"{URL}/{signed.id}"
    assert client.patch(one, json={"label": "Me"}).json()[0]["label"] == "Me"
    r = client.patch(one, json={"key": "sk-whatever"})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_request")
    assert store.get(signed.id).credential.access == "at-SECRET"


def test_moving_the_default_answers_with_every_connection(client) -> None:
    first = add(client, "Work").json()["id"]
    second = add(client, "Personal").json()["id"]
    body = {"default": True, "defaultModel": "claude-fable-5-2"}
    client.patch(f"{URL}/{first}", json=body)
    got = client.patch(f"{URL}/{second}", json=body).json()
    assert [(c["id"], c["default"]) for c in got] == [(first, False), (second, True)]
    assert "defaultModel" not in got[0]


def test_a_key_is_deleted_once(client) -> None:
    made = add(client).json()
    one = f"{URL}/{made['id']}"
    assert client.delete(one).status_code == 204
    assert client.get(URL).json()["connections"] == []
    assert client.delete(one).status_code == 404
    assert client.patch(one, json={"label": "x"}).status_code == 404


def test_an_id_that_is_not_an_id_is_a_422(client) -> None:
    bad = f"{URL}/not-an-id"
    assert client.delete(bad).status_code == 422
    assert client.patch(bad, json={}).status_code == 422
    assert client.post(f"{bad}/key").status_code == 422


# ---- the one place a key comes out -----------------------------------------------------------------
def test_one_key_is_asked_for_with_a_post(client) -> None:
    made = add(client).json()
    r = client.post(f"{URL}/{made['id']}/key")
    assert r.status_code == 200 and r.json() == {"key": SECRET}
    got = client.get(f"{URL}/{made['id']}/key")
    assert got.status_code != 200 and SECRET not in got.text  # never a GET


def test_another_website_cannot_ask_for_it(client) -> None:
    made = add(client).json()
    r = client.post(
        f"{URL}/{made['id']}/key", headers={"Origin": "http://evil.example"}
    )
    assert (r.status_code, r.json()["error"]["code"]) == (403, "forbidden_origin")
    assert SECRET not in r.text
    ours = client.post(
        f"{URL}/{made['id']}/key", headers={"Origin": "http://localhost:9530"}
    )
    assert ours.json() == {"key": SECRET}


def test_a_sign_in_has_no_key_to_show_and_an_unknown_id_is_a_404(client) -> None:
    signed = sign_in()
    r = client.post(f"{URL}/{signed.id}/key")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict")
    assert "at-SECRET" not in r.text and "rt-SECRET" not in r.text
    assert client.post(f"{URL}/{'0' * 32}/key").status_code == 404


def test_no_key_reaches_a_log_line(client, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    made = add(client).json()
    client.get(URL)
    client.patch(
        f"{URL}/{made['id']}",
        json={"label": "Renamed", "key": "sk-ant-api03-SECRET-TWO"},
    )
    client.post(f"{URL}/{made['id']}/key")
    client.patch(
        f"{URL}/{made['id']}", json={"baseUrl": "https://x.example"}
    )  # refused
    client.delete(f"{URL}/{made['id']}")
    assert "SECRET" not in caplog.text


def test_a_damaged_file_is_said_so_without_what_is_in_it(client, home) -> None:
    config.MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "id": "0" * 32,
        "provider": "openai",
        "label": "A",
        "credential": {"type": "apiKey", "key": "sk-LEAKED", "extra": 1},
    }
    config.MODELS_FILE.write_text(json.dumps([entry]))
    r = client.get(URL)
    assert (r.status_code, r.json()["error"]["code"]) == (500, "corrupt_file")
    assert "sk-LEAKED" not in r.text


def test_making_one_the_default_takes_the_preferred_model(client) -> None:
    made = add(client, provider="openai").json()["id"]
    (got,) = client.patch(f"{URL}/{made}", json={"default": True}).json()
    assert got["defaultModel"] == "gpt-new" and "modelDeprecated" not in got
    # said again, it keeps the model chosen since
    client.patch(f"{URL}/{made}", json={"defaultModel": "gpt-old"})
    (got,) = client.patch(f"{URL}/{made}", json={"default": True}).json()
    assert got["defaultModel"] == "gpt-old" and got["modelDeprecated"] is True


def test_a_provider_without_a_preferred_model_cannot_be_made_default_alone(
    client,
) -> None:
    made = add(client, provider="google").json()["id"]
    r = client.patch(f"{URL}/{made}", json={"default": True})
    assert r.status_code == 422 and "preferred" in r.json()["error"]["message"]


def test_the_list_offers_only_the_names_worth_offering(client) -> None:
    got = client.get(URL).json()
    assert [p["id"] for p in got.pop("providers")] == ["openai", "google", "anthropic"]
    assert got == {
        "connections": [],
        "models": {
            "anthropic": ["claude-fable-5-2"],
            "openai": ["gpt-new", "gpt-4o"],
            "google": ["gemini-x"],
        },
        "efforts": ["low", "medium", "high", "xhigh", "max"],
        "defaultEffort": "medium",
    }
