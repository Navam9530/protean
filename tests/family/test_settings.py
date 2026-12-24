"""configuration/<drafts|families>/<family>/<agent>.json: this device's runtime settings for an agent."""

from protean import config
from protean.family import settings as settings_store
from protean.family.settings import AgentConfig
from protean.providers import connections as connections_store
from protean.providers.schemas import ApiKey, Connection, Provider
from protean.runtime import agent_info

REASONING = "claude-fable-5-2"  # anthropic, in helpers.small_catalogue: reasoning, 1,000,000 tokens
PLAIN = "gpt-4o"  # openai, in helpers.small_catalogue: not reasoning, 128,000 tokens


def add_connection(
    *,
    label: str = "Work",
    provider: Provider = "anthropic",
    default: bool = False,
    default_model: str | None = None,
) -> Connection:
    return connections_store.add(
        Connection(
            id=connections_store.new_id(),
            provider=provider,
            label=label,
            credential=ApiKey(type="apiKey", key="sk-ant-secret"),
            default=default,
            default_model=default_model,
        )
    )


def anthropic_key(
    *, default: bool = False, default_model: str | None = None
) -> Connection:
    provider = "openai" if default_model == PLAIN else "anthropic"
    return add_connection(
        default=default, default_model=default_model, provider=provider
    )


# ---- the files ------------------------------------------------------------------------------


def write(agents: dict[str, AgentConfig], ids: list[str] | None = None) -> None:
    settings_store.write("draft", "navam_crew", ids or list(agents), agents)


def read(agent_id: str = "lead", scope: settings_store.Scope = "draft") -> AgentConfig:
    return settings_store.read(scope, "navam_crew", agent_id)


def test_nothing_set_reads_back_empty(home) -> None:
    assert read() == AgentConfig()


def test_every_agent_gets_a_file_with_only_its_colour(home) -> None:
    settings_store.write("draft", "navam_crew", ["lead", "builder"])
    folder = settings_store.folder("draft", "navam_crew")
    assert sorted(p.name for p in folder.iterdir()) == ["builder.json", "lead.json"]
    assert list(read().changed()) == ["color"]


def test_only_what_was_changed_is_stored(home) -> None:
    write({"lead": AgentConfig(model="m1", effort="high", summarization_prompt=" ")})
    assert sorted(read().changed()) == ["color", "effort", "model"]


def test_a_field_left_out_of_a_rewrite_is_cleared(home) -> None:
    write({"lead": AgentConfig(model="m1", effort="high")})
    write({"lead": AgentConfig(model="m1")})
    assert read().effort is None and read().model == "m1"


def test_an_agent_not_sent_keeps_what_it_has(home) -> None:
    write({"lead": AgentConfig(model="m1")})
    settings_store.write("draft", "navam_crew", ["lead"])
    assert read().model == "m1"


def test_the_files_of_agents_that_are_gone_are_removed(home) -> None:
    write({"lead": AgentConfig(), "gone": AgentConfig()})
    settings_store.write("draft", "navam_crew", ["lead"])
    assert set(settings_store.read_all("draft", "navam_crew")) == {"lead"}


def test_a_colour_never_changes_once_given(home) -> None:
    settings_store.write("draft", "navam_crew", ["lead"])
    first = read().color
    write({"lead": AgentConfig(model="m1")})  # sent without its colour
    assert read().color == first
    write({"lead": AgentConfig(color="#123456")})
    assert read().color == "#123456"


def test_colours_in_one_family_do_not_repeat_within_the_palette(home) -> None:
    ids = [f"a{i}" for i in range(len(config.PALETTE))]
    settings_store.write("draft", "navam_crew", ids)
    found = settings_store.read_all("draft", "navam_crew").values()
    assert len({c.color for c in found}) == len(config.PALETTE)


def test_a_draft_and_its_family_have_their_own_until_one_is_saved(home) -> None:
    write({"lead": AgentConfig(model="m1")})
    settings_store.promote("navam_crew")
    assert read(scope="family").model == "m1"
    assert not settings_store.folder("draft", "navam_crew").exists()
    settings_store.fork("navam_crew")
    write({"lead": AgentConfig(model="m2")})
    assert read(scope="family").model == "m1" and read().model == "m2"
    settings_store.delete("draft", "navam_crew")
    assert read(scope="family").model == "m1"


# ---- resolve(): defaults ----------------------------------------------------------------------


def resolve(cfg: AgentConfig | None = None, *, has_skills: bool = False):
    return agent_info.resolve("lead", cfg or AgentConfig(), has_skills=has_skills)


def test_with_nothing_set_and_no_default_connection_there_is_nothing_to_use(
    home,
) -> None:
    info = resolve()
    assert info.connection_id is None and info.model is None
    assert info.context_window is None


def test_an_agents_own_model_wins_over_the_default(home) -> None:
    add_connection(
        label="Default", provider="openai", default=True, default_model=PLAIN
    )
    own = add_connection(label="Own")
    info = resolve(AgentConfig(connection_id=own.id, model=REASONING))
    assert (info.connection_id, info.model) == (own.id, REASONING)
    assert info.context_window == 1_000_000


def test_an_agent_with_nothing_of_its_own_uses_the_default_model(home) -> None:
    anthropic_key(default=True, default_model=REASONING)
    info = resolve()
    assert info.model == REASONING and info.default_effort == config.DEFAULT_EFFORT
    assert info.efforts == list(config.EFFORTS)


def test_a_typed_model_not_in_the_catalogue_needs_its_own_context_window(home) -> None:
    anthropic_key(default=True, default_model="a-made-up-model")
    info = resolve()
    assert not info.known_model and info.context_window is None
    assert resolve(AgentConfig(context_window=50_000)).context_window == 50_000


def test_a_deleted_connection_has_no_window(home) -> None:
    gone = anthropic_key()
    connections_store.remove(gone.id)
    info = resolve(AgentConfig(connection_id=gone.id, model=REASONING))
    assert not info.known_model and info.context_window is None


def test_a_model_that_cannot_reason_has_no_efforts(home) -> None:
    anthropic_key(default=True, default_model=PLAIN)
    assert resolve().efforts == []


def test_compaction_tokens_are_capped_below_the_reserve(home) -> None:
    anthropic_key(default=True, default_model=PLAIN)  # 128,000 tokens
    assert resolve().compaction_tokens == 128_000 - config.RESERVE_TOKENS


def test_the_tool_budget_is_a_share_of_the_window(home) -> None:
    anthropic_key(default=True, default_model=PLAIN)
    assert resolve().tool_budget_tokens == 12_800
    assert resolve(AgentConfig(tool_budget_pct=25)).tool_budget_tokens == 32_000


def test_bash_is_on_unless_turned_off_and_locked_on_by_skills(home) -> None:
    off = AgentConfig(bash=False)
    assert agent_info.bash_on(AgentConfig(), has_skills=False)
    assert not agent_info.bash_on(off, has_skills=False)
    assert agent_info.bash_on(off, has_skills=True)
    assert resolve(off, has_skills=True).bash_locked is not None
    assert resolve(off).bash_locked is None


def test_a_deprecated_model_is_said_to_be(home) -> None:
    add_connection(provider="openai", default=True, default_model="gpt-old")
    info = resolve()
    assert info.known_model and info.model_deprecated
