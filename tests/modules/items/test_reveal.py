import pytest

from protean.modules.items import reveal as service


def reveal(client, scope: str, name: str, **body):
    """The address says which draft or family; the body says which folder of it."""
    return client.post(f"/api/families/{name}/reveal", json=body)


@pytest.fixture
def opened(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(service, "open_folder", calls.append)
    return calls


def test_a_draft_folder_is_opened(client, home, opened) -> None:
    (home / "drafts" / "me_crew").mkdir(parents=True)
    (home / "drafts" / "me_crew" / "family.json").write_text(
        "{}"
    )  # what makes it a draft
    r = reveal(client, "draft", "me_crew")
    assert r.status_code == 204 and opened == [home / "drafts" / "me_crew"]


def test_a_skill_folder_is_opened(client, home, opened) -> None:
    skill = home / "families" / "me_crew" / "skills" / "lead" / "review"
    skill.mkdir(parents=True)
    body = {
        "scope": "family",
        "name": "me_crew",
        "kind": "skills",
        "agentId": "lead",
        "itemId": "review",
    }
    assert reveal(client, **body).status_code == 204
    assert opened == [skill]


def test_a_missing_folder_is_not_found(client, opened) -> None:
    r = reveal(client, "draft", "me_nope")
    assert r.status_code == 404 and opened == []


@pytest.mark.parametrize(
    "body",
    [
        {
            "scope": "draft",
            "name": "me_crew",
            "kind": "skills",
        },  # kind, agent and item go together
        {"scope": "draft", "name": "not-a-name"},
        {
            "scope": "draft",
            "name": "me_crew",
            "kind": "skills",
            "agentId": "..",
            "itemId": "x",
        },
        {"scope": "draft", "name": "me_crew", "path": "/etc"},
    ],
)
def test_bad_requests_are_refused(client, opened, body) -> None:
    assert reveal(client, **body).status_code == 422 and opened == []
