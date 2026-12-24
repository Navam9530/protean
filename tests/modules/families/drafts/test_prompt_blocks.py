"""The blocks of an agent's prompt, as autosave writes them."""

import json

import pytest

from protean.core import profile
from protean.family import prompt_sections

NAME = "me_my-crew"
URL = f"/api/drafts/{NAME}"
SHOWN = f"/api/families/{NAME}"  # where it is opened


@pytest.fixture(autouse=True)
def signed_in(client) -> None:
    profile.set_github("me", None)


@pytest.fixture
def doc(client) -> dict:
    client.post("/api/drafts", json={"kind": "blank", "repo": "my-crew"})
    body = client.get(SHOWN).json()
    body["prompts"]["root"] = "You lead."
    autosave(client, body)
    return body


def autosave(client, doc: dict, **extra) -> dict:
    """Send the document as the UI does, and take over the prompts the backend rewrote."""
    sent = {"family": doc["family"], "prompts": doc["prompts"], **extra}
    r = client.put(URL, json=sent)
    assert r.status_code == 200, r.text
    doc["prompts"].update(r.json()["prompts"])
    return r.json()


def add_child(doc: dict, agent_id: str = "one", description: str = "Does it.") -> None:
    child = {"id": agent_id, "name": agent_id, "description": description}
    doc["family"]["agents"].setdefault("sub-agents", []).append(child)
    doc["prompts"][agent_id] = ""


def upload_skill(client, skill_id: str, text: str) -> None:
    files = [("files", (f"{skill_id}/SKILL.md", text.encode()))]
    r = client.put(f"{URL}/agents/root/skills/{skill_id}", files=files)
    assert r.status_code == 200, r.text


def on_disk(home, agent_id: str = "root") -> str:
    return (home / "drafts" / NAME / "prompts" / f"{agent_id}.md").read_text()


def test_the_first_sub_agent_brings_both_blocks(client, home, doc) -> None:
    add_child(doc)
    out = autosave(client, doc)
    assert list(out["prompts"]) == ["root"]
    text = out["prompts"]["root"]
    assert text.startswith("You lead.\n\n<sub_agents>")
    assert "- one: Does it." in text and prompt_sections.tools_block() in text
    assert on_disk(home) == text


def test_the_last_sub_agent_takes_them_away(client, doc) -> None:
    add_child(doc)
    autosave(client, doc)
    del doc["family"]["agents"]["sub-agents"], doc["prompts"]["one"]
    assert autosave(client, doc)["prompts"] == {"root": "You lead."}


def test_a_new_description_rewrites_only_the_list(client, doc) -> None:
    add_child(doc)
    autosave(client, doc)
    doc["prompts"]["root"] = doc["prompts"]["root"].replace("to work with", "with")
    autosave(client, doc)  # the person's edit of the tools block
    doc["family"]["agents"]["sub-agents"][0]["description"] = "Does more."
    text = autosave(client, doc)["prompts"]["root"]
    assert "- one: Does more." in text and "Use these tools with them" in text


def test_nothing_listed_changes_nothing(client, doc) -> None:
    add_child(doc)
    autosave(client, doc)
    doc["prompts"]["root"] = "All my own."
    assert autosave(client, doc)["prompts"] == {}


def test_an_undo_keeps_the_block_it_brings_back(client, home, doc) -> None:
    add_child(doc)
    autosave(client, doc)
    edited = doc["prompts"]["root"].replace("delegate", "hand")
    doc["prompts"]["root"] = edited
    autosave(client, doc)  # the person's own words inside the block
    before = {"family": doc["family"], "prompts": dict(doc["prompts"])}
    before["family"] = client.get(SHOWN).json()["family"]
    add_child(doc, "two")
    autosave(client, doc)
    assert autosave(client, before)["prompts"] == {}  # undone
    assert on_disk(home) == edited


def test_rebuild_writes_the_blocks_whatever_they_hold(client, doc) -> None:
    add_child(doc)
    autosave(client, doc)
    doc["prompts"]["root"] = "You lead.\n\n<sub_agents>\nold\n</sub_agents>"
    text = autosave(client, doc, rebuildPrompts=["root"])["prompts"]["root"]
    assert "- one: Does it." in text and "<agent_tools>" in text


def test_a_listed_skill_is_described_from_its_file(client, home, doc) -> None:
    upload_skill(client, "lint", "---\ndescription: Lints code.\n---\n")
    doc["family"]["agents"]["skills"] = [{"id": "lint"}]
    text = autosave(client, doc)["prompts"]["root"]
    assert "<description>Lints code.</description>" in text
    assert "<location>skills/root/lint/SKILL.md</location>" in text
    assert str(home) not in text  # the path is inside the family

    upload_skill(client, "lint", "---\ndescription: Lints it all.\n---\n")
    assert autosave(client, doc)["prompts"] == {}  # the list is the same
    again = autosave(client, doc, rebuildPrompts=["root"])["prompts"]["root"]
    assert "Lints it all." in again


def test_a_skill_that_was_never_uploaded_adds_no_block(client, doc) -> None:
    doc["family"]["agents"]["skills"] = [{"id": "nothing"}]
    assert autosave(client, doc)["prompts"] == {}


def test_an_optional_key_with_nothing_in_it_is_not_stored(client, home, doc) -> None:
    doc["family"]["agents"].update({"mcps": [], "skills": [], "sub-agents": []})
    autosave(client, doc)
    stored = (home / "drafts" / NAME / "family.json").read_text()
    assert not {"mcps", "skills", "sub-agents"} & set(json.loads(stored)["agents"])


# ---- the warning about a prompt with no instructions ------------------------------------


def prompt_warnings(client, text: str) -> list[dict]:
    body = client.get(SHOWN).json()
    body["prompts"]["root"] = text
    issues = client.put(URL, json=body).json()["issues"]
    return [i for i in issues if i["agentId"] == "root" and i["field"] == "prompt"]


def test_blocks_alone_are_not_instructions(client, doc) -> None:
    only_blocks = (
        prompt_sections.tools_block() + "\n\n<sub_agents>\n- a: b\n</sub_agents>"
    )
    assert len(prompt_warnings(client, only_blocks)) == 1


def test_blocks_after_the_persons_own_text_do_not_raise_the_warning(
    client, doc
) -> None:
    text = "You lead the team.\n\n" + prompt_sections.tools_block()
    assert prompt_warnings(client, text) == []
