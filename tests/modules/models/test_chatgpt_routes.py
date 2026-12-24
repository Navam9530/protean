"""The endpoints of signing in with ChatGPT, and of what a sign-in changes and ends. The sign-in is a stream
that must be read while it goes on, so it is tried on the app listening on a real port, as the browser's
screen uses it; OpenAI's sign-in server is mocked. No token is ever in an answer or in a log."""

import json
import logging
import time

import httpx2
import httpx2_respx
import pytest
from chatgpt_fake import address, form, openai, status_of
from helpers import Events, read_stream

from protean import config
from protean.providers import chatgpt
from protean.providers import connections as store
from protean.providers import openai_oauth as oauth
from protean.providers.schemas import ApiKey, Connection, OAuth

URL = "/api/models"
SIGN_IN = f"{URL}/openai/chatgpt/sign-in"
CALLBACK = f"{URL}/openai/chatgpt/callback"
TOKENS = ("at-1", "rt-1", "old-at", "old-rt")


def sign_in_of(label: str = "Home plan", **more) -> Connection:
    return store.add(
        Connection(
            id=store.new_id(),
            provider="openai",
            label=label,
            credential=OAuth(
                type="oauth",
                access="old-at",
                refresh="old-rt",
                expires_at=time.time() + 3600,
                client_id="client-1",
                email="me@x.test",
                **more,
            ),
        )
    )


def ended_of(label: str = "Home plan", **more) -> Connection:
    """A sign-in that has ended, or was signed out: no tokens, and what says which account it was."""
    return store.add(
        Connection(
            id=store.new_id(),
            provider="openai",
            label=label,
            credential=OAuth(
                type="oauth",
                client_id="client-1",
                subject="user-1",
                email="me@x.test",
                ended=True,
                **more,
            ),
        )
    )


def stream(live: str, person=lambda info: None, **body) -> Events:
    """Sign in through the app, doing `person` at the address the stream gives."""
    with httpx2.stream("POST", live + SIGN_IN, json=body, timeout=30) as response:
        return read_stream(response, person)


def comes_back(info: dict, **params) -> None:
    assert status_of(address(info, **params)) == 200


# ---- the sign-in stream ---------------------------------------------------------------------------------------------
def test_signing_in_through_the_app(live, caplog) -> None:
    with httpx2_respx.mock as m, caplog.at_level(logging.DEBUG):
        token = openai(m)
        got = stream(live, comes_back, background=True)
    assert [name for name, _ in got] == ["url", "done"]
    url = got[0][1]
    assert url["authorizationUrl"].startswith(oauth.AUTHORIZE_URL + "?")
    assert url["redirectUri"].startswith("http://127.0.0.1:")

    made = got[1][1][
        "connection"
    ]  # as the list shows a connection: what it is, not what it holds
    assert made == {
        "id": made["id"],
        "provider": "openai",
        "label": "ChatGPT (me@x.test)",
        "type": "oauth",
        "email": "me@x.test",
        "expiresAt": made["expiresAt"],
        "background": True,
        "ended": False,
        "signedOut": False,
        "default": False,
    }
    assert httpx2.get(live + URL).json()["connections"] == [made]
    assert token.call_count == 1
    kept = json.loads(config.MODELS_FILE.read_text())[0]["credential"]
    assert (kept["access"], kept["refresh"]) == (
        "at-1",
        "rt-1",
    )  # kept, but not given out
    for secret in TOKENS:
        assert secret not in json.dumps(got) and secret not in caplog.text


def test_the_address_the_browser_ended_at_can_be_pasted_through_the_app(live) -> None:
    def far_away(info: dict) -> None:
        sent = httpx2.post(live + CALLBACK, json={"url": address(info)})
        assert sent.status_code == 204

    with httpx2_respx.mock as m:
        openai(m)
        got = stream(live, far_away)
    assert got[-1][0] == "done"


def test_a_paste_that_is_not_an_address_the_browser_ended_at(live) -> None:
    def wrong(info: dict) -> None:
        sent = httpx2.post(live + CALLBACK, json={"url": "https://example.com"})
        assert (sent.status_code, sent.json()["error"]["code"]) == (
            422,
            "invalid_request",
        )
        refusal = address(info, code=None, error="access_denied")
        assert httpx2.post(live + CALLBACK, json={"url": refusal}).status_code == 204

    with httpx2_respx.mock as m:
        openai(m)
        got = stream(live, wrong)
    assert got[-1] == (
        "error",
        {
            "code": "sign_in_failed",
            "message": "You did not allow the sign-in on ChatGPT.",
        },
    )
    assert store.connections() == []


def test_a_paste_with_no_sign_in_going_on_and_a_paste_that_is_not_one(client) -> None:
    pasted = client.post(
        CALLBACK, json={"url": "http://127.0.0.1:1/auth/callback?code=x"}
    )
    assert (pasted.status_code, pasted.json()["error"]["code"]) == (404, "not_found")
    assert client.post(CALLBACK, json={}).status_code == 422
    assert client.post(CALLBACK, json={"url": "x", "more": 1}).status_code == 422


def test_a_second_sign_in_while_one_goes_on_is_busy(live) -> None:
    def again(info: dict) -> None:
        assert stream(live) == [
            (
                "error",
                {
                    "code": "busy",
                    "message": "A sign-in with ChatGPT is already going on.",
                },
            )
        ]
        comes_back(info)

    with httpx2_respx.mock as m:
        openai(m)
        assert stream(live, again)[-1][0] == "done"
    assert chatgpt._going is None


def test_a_label_that_is_taken_is_an_error_event_and_nothing_is_started(live) -> None:
    sign_in_of("Work plan")
    got = stream(live, label="work plan")
    assert [name for name, _ in got] == ["error"]
    assert got[0][1]["code"] == "already_exists"
    assert chatgpt._going is None


def test_a_closed_stream_ends_the_sign_in(live) -> None:
    with httpx2.stream("POST", live + SIGN_IN, json={}, timeout=30) as response:
        for line in response.iter_lines():
            if line.startswith("event: url"):
                break  # the browser's tab was closed: the stream with it
    deadline = time.monotonic() + 5
    while chatgpt._going is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert chatgpt._going is None
    assert store.connections() == []


def test_signing_in_again_through_the_app_keeps_the_connection(live) -> None:
    old = sign_in_of("Home plan", ended=True)
    with httpx2_respx.mock as m:
        token = openai(m)
        got = stream(live, comes_back, connectionId=old.id)
    made = got[-1][1]["connection"]
    assert made["id"] == old.id and made["label"] == "Home plan"
    assert made["ended"] is False
    assert form(token)["client_id"] == "client-1"
    assert [c.id for c in store.connections()] == [old.id]


def test_signing_in_again_a_connection_that_is_not_there(live) -> None:
    got = stream(live, connectionId="0" * 32)
    assert [(name, data["code"]) for name, data in got] == [("error", "not_found")]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"connectionId": "not-an-id"}, id="not an id"),
        pytest.param({"label": ""}, id="empty label"),
        pytest.param({"label": "x" * 61}, id="long label"),
        pytest.param({"background": "perhaps"}, id="not a bool"),
        pytest.param({"unknown": 1}, id="unknown field"),
    ],
)
def test_a_request_that_is_not_right_is_a_422_before_any_stream(client, body) -> None:
    assert client.post(SIGN_IN, json=body).status_code == 422


# ---- what a sign-in lets change ------------------------------------------------------------------------------------
def test_a_sign_in_is_renamed_and_its_background_runs_are_set(client) -> None:
    signed = sign_in_of()
    one = f"{URL}/{signed.id}"
    got = client.patch(one, json={"label": "Renamed", "background": True})
    assert got.status_code == 200, got.text
    assert got.json()[0] == {
        "id": signed.id,
        "provider": "openai",
        "label": "Renamed",
        "type": "oauth",
        "email": "me@x.test",
        "expiresAt": got.json()[0]["expiresAt"],
        "background": True,
        "ended": False,
        "signedOut": False,
        "default": False,
    }
    again = client.patch(one, json={"background": False})  # one field alone is enough
    assert again.json()[0]["background"] is False
    assert again.json()[0]["label"] == "Renamed"
    kept = store.get(signed.id).credential
    assert isinstance(kept, OAuth) and (kept.access, kept.refresh) == (
        "old-at",
        "old-rt",
    )
    for secret in TOKENS:
        assert secret not in got.text + again.text


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"key": "sk-new"}, id="a key"),
        pytest.param({"baseUrl": "https://proxy.example/v1"}, id="an address"),
        pytest.param({"baseUrl": None}, id="no address"),
        pytest.param({"label": "Fine", "key": "sk-new"}, id="a label and a key"),
    ],
)
def test_a_sign_in_has_only_a_label_and_background_runs_to_change(client, body) -> None:
    signed = sign_in_of()
    got = client.patch(f"{URL}/{signed.id}", json=body)
    assert (got.status_code, got.json()["error"]["code"]) == (422, "invalid_request")
    assert got.json()["error"]["message"] == (
        "A sign-in has only a label, background runs and the default model to change."
    )
    assert store.get(signed.id) == signed  # nothing was changed, the label either


def test_a_key_has_no_background_runs(client) -> None:
    made = client.post(
        URL, json={"provider": "openai", "label": "Work", "key": "sk-SECRET"}
    ).json()
    got = client.patch(f"{URL}/{made['id']}", json={"background": True})
    assert (got.status_code, got.json()["error"]["code"]) == (422, "invalid_request")
    assert got.json()["error"]["message"] == "Only a sign-in has background runs."
    assert store.get(made["id"]).credential == ApiKey(type="apiKey", key="sk-SECRET")


def test_a_sign_in_cannot_take_the_label_of_another_key_of_openai(client) -> None:
    signed = sign_in_of()
    client.post(URL, json={"provider": "openai", "label": "Work", "key": "sk-1"})
    got = client.patch(f"{URL}/{signed.id}", json={"label": "WORK"})
    assert (got.status_code, got.json()["error"]["code"]) == (409, "already_exists")
    assert store.get(signed.id).label == "Home plan"


# ---- signing out ---------------------------------------------------------------------------------------------------------
def test_removing_a_sign_in_ends_it_at_openai_first(client) -> None:
    signed = sign_in_of()
    with httpx2_respx.mock as m:
        revoked = m.post(oauth.REVOKE_URL).respond(200)
        assert client.delete(f"{URL}/{signed.id}").status_code == 204
    assert form(revoked) == {
        "token": "old-rt",
        "token_type_hint": "refresh_token",
        "client_id": "client-1",
    }
    assert client.get(URL).json()["connections"] == []


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"return_value": httpx2.Response(503)}, id="503"),
        pytest.param(
            {"return_value": httpx2.Response(400, json={"error": "invalid_client"})},
            id="refused",
        ),
        pytest.param({"side_effect": httpx2.ConnectError("no route")}, id="no network"),
    ],
)
def test_a_sign_in_is_removed_even_when_openai_cannot_be_asked_and_that_is_said(
    client, caplog, answer
) -> None:
    signed = sign_in_of()
    with httpx2_respx.mock as m, caplog.at_level(logging.DEBUG):
        m.post(oauth.REVOKE_URL).mock(**answer)
        got = client.delete(f"{URL}/{signed.id}")
    assert (got.status_code, got.json()) == (
        200,
        {"revoked": False},
    )  # for the person to be told
    assert client.get(URL).json()["connections"] == []  # removed all the same
    assert "did not confirm" in caplog.text
    for secret in TOKENS:
        assert secret not in caplog.text + got.text


def test_removing_a_sign_in_that_has_ended_asks_nothing_of_openai(client) -> None:
    gone = ended_of()
    with httpx2_respx.mock:  # a call would be an error: nothing is mocked
        assert client.delete(f"{URL}/{gone.id}").status_code == 204
    assert client.get(URL).json()["connections"] == []


# ---- signing out, which keeps the account ----------------------------------------------------------
def test_signing_out_ends_the_sign_in_and_keeps_the_account(client) -> None:
    signed = sign_in_of()
    with httpx2_respx.mock as m:
        revoked = m.post(oauth.REVOKE_URL).respond(200)
        got = client.post(f"{URL}/{signed.id}/sign-out")
    assert got.status_code == 200, got.text
    assert got.json() == {
        "connection": {
            "id": signed.id,
            "provider": "openai",
            "label": "Home plan",
            "type": "oauth",
            "email": "me@x.test",
            "background": False,
            "ended": True,
            "signedOut": True,
            "default": False,
        },  # no `expiresAt`: there is no token
        "revoked": True,
    }
    assert form(revoked)["token"] == "old-rt"
    assert client.get(URL).json()["connections"] == [
        got.json()["connection"]
    ]  # still in the list
    kept = json.loads(config.MODELS_FILE.read_text())[0]["credential"]
    assert kept["clientId"] == "client-1" and "access" not in kept
    for secret in TOKENS:
        assert secret not in got.text and secret not in config.MODELS_FILE.read_text()


def test_signing_out_says_when_openai_did_not_confirm(client, caplog) -> None:
    signed = sign_in_of()
    with httpx2_respx.mock as m, caplog.at_level(logging.DEBUG):
        m.post(oauth.REVOKE_URL).mock(side_effect=httpx2.ConnectError("no route"))
        got = client.post(f"{URL}/{signed.id}/sign-out")
    assert got.status_code == 200 and got.json()["revoked"] is False
    assert got.json()["connection"]["signedOut"] is True  # signed out all the same
    for secret in TOKENS:
        assert secret not in caplog.text


def test_signing_out_a_sign_in_that_has_ended_asks_nothing_of_openai(client) -> None:
    gone = ended_of()
    with httpx2_respx.mock:  # a call would be an error: nothing is mocked
        got = client.post(f"{URL}/{gone.id}/sign-out")
    assert (
        got.json()["revoked"] is True and got.json()["connection"]["signedOut"] is True
    )


def test_signing_out_a_key_or_one_that_is_not_there_or_not_an_id(client) -> None:
    made = client.post(
        URL, json={"provider": "openai", "label": "Work", "key": "sk-SECRET"}
    ).json()
    keyed = client.post(f"{URL}/{made['id']}/sign-out")
    assert (keyed.status_code, keyed.json()["error"]["code"]) == (409, "conflict")
    gone = client.post(f"{URL}/{'0' * 32}/sign-out")
    assert (gone.status_code, gone.json()["error"]["code"]) == (404, "not_found")
    assert client.post(f"{URL}/not-an-id/sign-out").status_code == 422


def test_an_ended_sign_in_is_shown_without_a_token_end_and_can_be_changed(
    client,
) -> None:
    gone = ended_of(background=True)
    listed = client.get(URL).json()["connections"][0]
    assert listed["ended"] is True and "expiresAt" not in listed
    assert "signedOut" in listed and listed["signedOut"] is False  # OpenAI ended it
    got = client.patch(
        f"{URL}/{gone.id}", json={"label": "Renamed", "background": False}
    )
    assert got.status_code == 200 and got.json()[0]["label"] == "Renamed"
    assert got.json()[0]["ended"] is True  # renaming it does not bring it back


def test_signing_in_again_keeps_the_default_model(live) -> None:
    signed = sign_in_of()
    body = {"default": True, "defaultModel": "gpt-4o"}
    assert httpx2.patch(f"{live}{URL}/{signed.id}", json=body).status_code == 200
    with httpx2_respx.mock as m:
        openai(m)
        got = stream(live, comes_back, connectionId=signed.id)
    made = got[-1][1]["connection"]
    assert made["default"] is True and made["defaultModel"] == "gpt-4o"


def test_signing_in_again_after_signing_out_uses_the_saved_client(live) -> None:
    signed = sign_in_of()
    with httpx2_respx.mock as m:
        token = openai(m)
        m.post(oauth.REVOKE_URL).respond(200)
        assert httpx2.post(f"{live}{URL}/{signed.id}/sign-out").status_code == 200
        got = stream(live, comes_back, connectionId=signed.id)
    made = got[-1][1]["connection"]
    assert (
        made["id"] == signed.id
        and made["ended"] is False
        and made["signedOut"] is False
    )
    assert (
        form(token)["client_id"] == "client-1"
    )  # the client it had, not a new registration
    assert [c.id for c in store.connections()] == [signed.id]


def test_removing_a_key_does_not_call_openai_and_an_unknown_one_is_a_404(
    client,
) -> None:
    made = client.post(
        URL, json={"provider": "openai", "label": "Work", "key": "sk-SECRET"}
    ).json()
    with httpx2_respx.mock:  # a call to OpenAI would be an error: nothing is mocked
        assert client.delete(f"{URL}/{made['id']}").status_code == 204
        assert client.delete(f"{URL}/{made['id']}").status_code == 404
