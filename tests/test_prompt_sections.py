"""The tools block and the skills block of an agent's prompt, and what goes into them."""

from pathlib import Path

import pytest

from protean.family import prompt_sections as sections


def skill(folder: Path, agent: str, skill_id: str, text: str | bytes) -> Path:
    path = folder / "skills" / agent / skill_id / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode() if isinstance(text, str) else text)
    return path


def only_skill(block: str) -> str:
    """What is inside <available_skills>, as one string."""
    return block.split("<available_skills>\n")[1].split("\n</available_skills>")[0]


# ---- the tools block --------------------------------------------------------------------


def test_the_tools_block_has_the_seven_tools_in_their_tag() -> None:
    block = sections.tools_block()
    assert block.startswith("<agent_tools>\nUse these tools to work with them:\n")
    assert block.endswith("\n</agent_tools>")
    names = [line[2:].split(":")[0] for line in block.splitlines() if line[:2] == "- "]
    assert names == [
        "spawn",
        "fork",
        "resume",
        "list_agents",
        "release",
        "check_job",
        "cancel_job",
    ]


# ---- the skills block -------------------------------------------------------------------


def test_a_skill_is_listed_with_its_front_matter_and_a_path_inside_the_family(
    tmp_path: Path,
) -> None:
    skill(
        tmp_path,
        "log-analyst",
        "log-grep",
        "---\nname: log-grep\ndescription: Searches a log file.\n---\n\n# Log grep\n",
    )
    assert sections.skills_block(tmp_path, "log-analyst", ["log-grep"]) == (
        "<skills>\n"
        "The following skills provide specialized instructions for specific tasks. "
        "Load a skill's file when the task matches its description.\n"
        "<available_skills>\n"
        "  <skill>\n"
        "    <name>log-grep</name>\n"
        "    <description>Searches a log file.</description>\n"
        "    <location>skills/log-analyst/log-grep/SKILL.md</location>\n"
        "  </skill>\n"
        "</available_skills>\n"
        "</skills>"
    )


def test_the_location_never_names_where_the_family_is_on_this_machine(
    tmp_path: Path,
) -> None:
    skill(tmp_path, "root", "lint", "---\ndescription: d\n---\n")
    assert str(tmp_path) not in sections.skills_block(tmp_path, "root", ["lint"])


def test_a_skill_without_front_matter_gets_claude_codes_defaults(
    tmp_path: Path,
) -> None:
    skill(tmp_path, "root", "lint", "\n# Lint the code\n\nMore text.")
    block = only_skill(sections.skills_block(tmp_path, "root", ["lint"]))
    assert "<name>lint</name>" in block  # the folder name
    assert "<description>Lint the code</description>" in block  # no `#`


def test_front_matter_that_leaves_one_field_out_gets_its_default(
    tmp_path: Path,
) -> None:
    skill(tmp_path, "root", "a", "---\ndescription: Only this.\n---\nBody")
    skill(tmp_path, "root", "b", "---\nname: bee\n---\nThe body line.\nSecond.")
    a, b = sections.skills_block(tmp_path, "root", ["a", "b"]).split("</skill>")[:2]
    assert "<name>a</name>" in a and "<description>Only this.</description>" in a
    assert "<name>bee</name>" in b and "<description>The body line.</description>" in b


@pytest.mark.parametrize("style", [">-", ">", "|", "|-"])
def test_a_description_over_several_lines_is_one_line(
    tmp_path: Path, style: str
) -> None:
    skill(
        tmp_path,
        "root",
        "wrap",
        f"---\nname: wrap\ndescription: {style}\n  First part,\n  second part.\n---\n",
    )
    block = sections.skills_block(tmp_path, "root", ["wrap"])
    assert "<description>First part, second part.</description>" in block


def test_front_matter_that_is_not_yaml_gives_the_defaults(tmp_path: Path) -> None:
    skill(tmp_path, "root", "bad", "---\nname: [unclosed\n---\nFirst line.")
    block = only_skill(sections.skills_block(tmp_path, "root", ["bad"]))
    assert "<name>bad</name>" in block
    assert "<description>First line.</description>" in block


def test_front_matter_that_is_not_a_mapping_gives_the_defaults(tmp_path: Path) -> None:
    skill(tmp_path, "root", "list", "---\n- a\n- b\n---\nFirst line.")
    block = only_skill(sections.skills_block(tmp_path, "root", ["list"]))
    assert "<name>list</name>" in block and "First line." in block


def test_a_date_that_does_not_exist_does_not_break_the_block(tmp_path: Path) -> None:
    skill(tmp_path, "root", "when", "---\nname: when\nwhen: 2026-13-45\n---\nText.")
    block = only_skill(sections.skills_block(tmp_path, "root", ["when"]))
    assert "<name>when</name>" in block  # YAML raises ValueError for it


def test_windows_line_endings_and_a_byte_order_mark_are_fine(tmp_path: Path) -> None:
    skill(
        tmp_path,
        "root",
        "win",
        b"\xef\xbb\xbf---\r\nname: win\r\ndescription: From Windows.\r\n---\r\nBody\r\n",
    )
    assert "<description>From Windows.</description>" in sections.skills_block(
        tmp_path, "root", ["win"]
    )


def test_an_empty_front_matter_is_front_matter(tmp_path: Path) -> None:
    skill(tmp_path, "root", "empty", "---\n---\nThe text.")
    block = only_skill(sections.skills_block(tmp_path, "root", ["empty"]))
    assert "<description>The text.</description>" in block  # not "---"


def test_markup_in_a_skill_is_escaped(tmp_path: Path) -> None:
    skill(
        tmp_path,
        "root",
        "esc",
        '---\nname: "a&b"\ndescription: "Use <b>it</b> when \\"x\\" or \'y\'"\n---\n',
    )
    block = sections.skills_block(tmp_path, "root", ["esc"])
    assert "<name>a&amp;b</name>" in block
    assert (
        "<description>Use &lt;b&gt;it&lt;/b&gt; when &quot;x&quot; or &apos;y&apos;"
        "</description>" in block
    )


def test_a_skill_that_claude_code_keeps_from_the_model_is_listed_all_the_same(
    tmp_path: Path,
) -> None:
    # Protean has no /skill-name commands: a skill attached to an agent is one it may use.
    skill(tmp_path, "root", "quiet", "---\ndisable-model-invocation: true\n---\nx")
    assert "<name>quiet</name>" in sections.skills_block(tmp_path, "root", ["quiet"])


def test_skills_keep_the_order_they_are_asked_for_in(tmp_path: Path) -> None:
    for name in ("b", "a", "c"):
        skill(tmp_path, "root", name, f"---\ndescription: {name}\n---\n")
    block = sections.skills_block(tmp_path, "root", ["c", "a", "b"])
    assert [b.split("<name>")[1][0] for b in block.split("</name>")[:3]] == [
        "c",
        "a",
        "b",
    ]


def test_a_skill_with_no_file_or_a_link_is_left_out(tmp_path: Path) -> None:
    skill(tmp_path, "root", "real", "---\ndescription: d\n---\n")
    secret = tmp_path / "secret.txt"
    secret.write_text("not a skill")
    link = tmp_path / "skills" / "root" / "linked" / "SKILL.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(secret)
    block = sections.skills_block(tmp_path, "root", ["missing", "linked", "real"])
    assert block.count("<skill>") == 1 and "<name>real</name>" in block
    assert "not a skill" not in block


def test_no_skills_to_list_is_no_block(tmp_path: Path) -> None:
    assert sections.skills_block(tmp_path, "root", []) == ""
    assert sections.skills_block(tmp_path, "root", ["nothing-uploaded"]) == ""


def test_only_the_start_of_a_huge_skill_file_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("protean.config.SKILL_MD_READ_BYTES", 80)
    skill(tmp_path, "root", "big", "---\ndescription: Short.\n---\n" + "x" * 1_000_000)
    assert "<description>Short.</description>" in sections.skills_block(
        tmp_path, "root", ["big"]
    )


# ---- taking the blocks out --------------------------------------------------------------


def test_what_the_person_wrote_is_what_is_left_without_the_blocks() -> None:
    prompt = (
        "You lead.\n\n<sub_agents>\nx\n- a: b\n</sub_agents>\n\nBe brief.\n"
        "<agent_tools>\n- spawn: s\n</agent_tools>\n<skills>\n<available_skills>\n"
        "</available_skills>\n</skills>\n<other>kept</other>"
    )
    left = sections.without_blocks(prompt)
    assert "You lead." in left and "Be brief." in left and "<other>kept</other>" in left
    assert "sub_agents" not in left and "spawn" not in left and "available" not in left


def test_a_prompt_of_only_blocks_is_empty_without_them() -> None:
    prompt = sections.tools_block() + "\n\n<sub_agents>\n- a: b\n</sub_agents>"
    assert sections.without_blocks(prompt).strip() == ""
