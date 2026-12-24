"""The endpoint for the blocks of an agent's prompt that need the draft's folders."""

import pytest

from protean.core import profile
from protean.family import prompt_sections

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened
BLOCKS = f"{URL}/prompt-sections"


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def draft(client) -> dict:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    return client.get(SHOWN).json()


def upload_skill(client, agent: str, skill_id: str, text: str) -> None:
    files = [("files", (f"{skill_id}/SKILL.md", text.encode()))]
    r = client.put(f"{URL}/agents/{agent}/skills/{skill_id}", files=files)
    assert r.status_code == 200, r.text


def test_it_answers_with_the_tools_and_the_skills_of_each_agent(
    client, home, draft
) -> None:
    upload_skill(client, "root", "lint", "---\ndescription: Lints code.\n---\n")
    r = client.post(BLOCKS, json={"skills": {"root": ["lint"], "other": []}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["tools"] == prompt_sections.tools_block()
    assert "<description>Lints code.</description>" in out["skills"]["root"]
    assert "<location>skills/root/lint/SKILL.md</location>" in out["skills"]["root"]
    assert str(home) not in out["skills"]["root"]  # the path is inside the family
    assert out["skills"]["other"] == ""  # nothing to list is not a block


def test_it_reads_the_draft_even_before_autosave_has_listed_the_skill(
    client, draft
) -> None:
    upload_skill(client, "root", "lint", "---\ndescription: d\n---\n")
    assert "skills" not in draft["family"]["agents"]  # not listed in family.json
    out = client.post(BLOCKS, json={"skills": {"root": ["lint"]}}).json()
    assert "<name>lint</name>" in out["skills"]["root"]


def test_a_skill_that_is_not_uploaded_yet_is_left_out_without_an_error(
    client, draft
) -> None:
    out = client.post(BLOCKS, json={"skills": {"root": ["nothing"]}}).json()
    assert out["skills"] == {"root": ""}


def test_asking_for_no_skills_still_gives_the_tools(client, draft) -> None:
    out = client.post(BLOCKS, json={}).json()
    assert out == {"tools": prompt_sections.tools_block(), "skills": {}}


def test_a_draft_that_does_not_exist_is_a_404(client) -> None:
    r = client.post("/api/drafts/me_nope/prompt-sections", json={"skills": {}})
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")


@pytest.mark.parametrize(
    "skills", [{"../x": ["a"]}, {"root": ["../x"]}, {"Root": []}, {"root": ["A b"]}]
)
def test_an_id_that_is_not_an_id_is_refused(client, draft, skills) -> None:
    assert client.post(BLOCKS, json={"skills": skills}).status_code == 422


# ---- the warning about a prompt with no instructions ------------------------------------


def prompt_warnings(client, text: str) -> list[dict]:
    doc = client.get(SHOWN).json()
    doc["prompts"]["root"] = text
    issues = client.put(URL, json=doc).json()["issues"]
    return [i for i in issues if i["agentId"] == "root" and i["field"] == "prompt"]


def test_blocks_alone_are_not_instructions(client, draft) -> None:
    only_blocks = (
        prompt_sections.tools_block() + "\n\n<sub_agents>\n- a: b\n</sub_agents>"
    )
    assert len(prompt_warnings(client, only_blocks)) == 1


def test_blocks_after_the_persons_own_text_do_not_raise_the_warning(
    client, draft
) -> None:
    text = "You lead the team.\n\n" + prompt_sections.tools_block()
    assert prompt_warnings(client, text) == []
