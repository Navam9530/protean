"""configuration/<family>/<agent>.json: this device's runtime settings for an agent."""

from protean import config
from protean.configuration import store
from protean.configuration.schemas import (
    DEFAULT_BASH_TIMEOUT,
    DEFAULT_COMPACTION_PCT,
    DEFAULT_EFFORT,
    DEFAULT_MAX_ACTIVE,
    DEFAULT_MAX_BACKGROUND,
    DEFAULT_TOOL_BUDGET_PCT,
    RESERVE_TOKENS,
    AgentConfig,
)
from protean.models import store as models_store
from protean.models.schemas import ApiKey, Connection, Provider

REASONING = "claude-fable-5-2"  # anthropic, in helpers.small_catalogue: reasoning, 1,000,000 tokens
PLAIN = "gpt-4o"  # openai, in helpers.small_catalogue: not reasoning, 128,000 tokens


def add_connection(
    *,
    label: str = "Work",
    provider: Provider = "anthropic",
    default: bool = False,
    default_model: str | None = None,
) -> Connection:
    return models_store.add(
        Connection(
            id=models_store.new_id(),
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


# ---- reading and writing one agent's file -----------------------------------------------------


def test_nothing_set_reads_back_empty(home) -> None:
    assert store.read("navam_crew", "lead") == AgentConfig()


def test_what_is_written_is_what_is_read_back(home) -> None:
    cfg = AgentConfig(model="claude-fable-5-2", effort="high", tool_budget_pct=25)
    store.write("navam_crew", "lead", cfg)
    assert store.read("navam_crew", "lead") == cfg


def test_a_field_left_out_of_a_rewrite_is_cleared(home) -> None:
    store.write(
        "navam_crew", "lead", AgentConfig(model="claude-fable-5-2", effort="high")
    )
    store.write(
        "navam_crew", "lead", AgentConfig(model="claude-fable-5-2")
    )  # effort dropped
    assert store.read("navam_crew", "lead").effort is None


def test_writing_nothing_leaves_no_file(home) -> None:
    store.write("navam_crew", "lead", AgentConfig())
    assert not (config.CONFIGURATION_DIR / "navam_crew" / "lead.json").exists()


def test_read_all_is_by_agent_id(home) -> None:
    store.write("navam_crew", "lead", AgentConfig(model="m1"))
    store.write("navam_crew", "builder", AgentConfig(model="m2"))
    assert {k: v.model for k, v in store.read_all("navam_crew").items()} == {
        "lead": "m1",
        "builder": "m2",
    }


def test_prune_removes_only_the_agents_not_kept(home) -> None:
    store.write("navam_crew", "lead", AgentConfig(model="m1"))
    store.write("navam_crew", "gone", AgentConfig(model="m2"))
    store.prune("navam_crew", {"lead"})
    assert set(store.read_all("navam_crew")) == {"lead"}


def test_prune_removes_the_folder_once_empty(home) -> None:
    store.write("navam_crew", "lead", AgentConfig(model="m1"))
    store.prune("navam_crew", set())
    assert not (config.CONFIGURATION_DIR / "navam_crew").exists()


def test_delete_family_removes_everything(home) -> None:
    store.write("navam_crew", "lead", AgentConfig(model="m1"))
    store.delete_family("navam_crew")
    assert not (config.CONFIGURATION_DIR / "navam_crew").exists()


def test_delete_family_is_fine_when_there_is_nothing(home) -> None:
    store.delete_family("navam_crew")  # does not raise


# ---- colour ---------------------------------------------------------------------------------


def test_every_agent_gets_a_colour_and_it_never_changes(home) -> None:
    first = store.ensure_colors("navam_crew", ["lead", "builder"])
    assert set(first) == {"lead", "builder"}
    assert all(c.startswith("#") for c in first.values())
    again = store.ensure_colors("navam_crew", ["lead", "builder"])
    assert again == first  # not reassigned


def test_a_colour_set_by_hand_is_kept(home) -> None:
    store.write("navam_crew", "lead", AgentConfig(color="#123456"))
    assert store.ensure_colors("navam_crew", ["lead"])["lead"] == "#123456"


def test_colours_in_one_family_do_not_repeat_within_the_palette(home) -> None:
    ids = [f"a{i}" for i in range(len(store.PALETTE))]
    colors = store.ensure_colors("navam_crew", ids)
    assert len(set(colors.values())) == len(store.PALETTE)  # every colour used once


# ---- resolve(): defaults ----------------------------------------------------------------------


def test_with_nothing_set_and_no_default_connection_everything_is_unresolved(
    home,
) -> None:
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.connection_id.value is None and eff.connection_id.source == "default"
    assert eff.model.value is None
    assert eff.context_window.value is None


def test_an_agents_own_model_wins_over_the_default(home) -> None:
    default = add_connection(
        label="Default", provider="openai", default=True, default_model=PLAIN
    )
    own = add_connection(label="Own")
    eff = store.resolve(
        "navam_crew",
        "lead",
        AgentConfig(connection_id=own.id, model=REASONING),
        has_skills=False,
    )
    assert eff.connection_id == store.Resolved(value=own.id, source="stored")
    assert eff.model == store.Resolved(value=REASONING, source="stored")
    assert eff.context_window.value == 1_000_000  # the catalogue's, not anything typed
    assert default.id != own.id  # sanity: two different connections exist


def test_an_agent_with_nothing_of_its_own_inherits_the_default_model_and_effort(
    home,
) -> None:
    anthropic_key(default=True, default_model=REASONING)
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.model == store.Resolved(value=REASONING, source="default")
    assert eff.effort is not None and eff.effort.value == DEFAULT_EFFORT


def test_a_typed_model_not_in_the_catalogue_needs_its_own_context_window(home) -> None:
    anthropic_key(default=True, default_model="a-made-up-model")
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert not eff.known_model
    assert eff.context_window.value is None
    eff = store.resolve(
        "navam_crew", "lead", AgentConfig(context_window=50_000), has_skills=False
    )
    assert eff.context_window == store.Resolved(value=50_000, source="stored")


def test_a_deleted_connection_resolves_to_nothing(home) -> None:
    gone = anthropic_key()
    models_store.remove(gone.id)
    eff = store.resolve(
        "navam_crew",
        "lead",
        AgentConfig(connection_id=gone.id, model=REASONING),
        has_skills=False,
    )
    assert not eff.known_model  # no provider to look the model up with
    assert eff.context_window.value is None


def test_effort_is_hidden_for_a_model_that_cannot_reason(home) -> None:
    anthropic_key(default=True, default_model=PLAIN)
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.effort is None


def test_compaction_tokens_are_capped_below_the_reserve(home) -> None:
    anthropic_key(default=True, default_model=PLAIN)  # 128,000 tokens
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.compaction_pct.value == DEFAULT_COMPACTION_PCT
    assert (
        eff.compaction_tokens is not None
        and eff.compaction_tokens <= 128_000 - RESERVE_TOKENS
    )


def test_the_tool_budget_is_a_share_of_the_window(home) -> None:
    anthropic_key(default=True, default_model=PLAIN)  # 128,000 tokens
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.tool_budget_pct.value == DEFAULT_TOOL_BUDGET_PCT
    assert eff.tool_budget_tokens == 12_800
    eff = store.resolve(
        "navam_crew", "lead", AgentConfig(tool_budget_pct=25), has_skills=False
    )
    assert eff.tool_budget_tokens == 32_000


def test_bash_is_locked_on_when_the_agent_has_skills(home) -> None:
    eff = store.resolve("navam_crew", "lead", AgentConfig(bash=False), has_skills=True)
    assert eff.bash.value is True and eff.bash_locked is not None


def test_bash_can_be_turned_off_without_skills(home) -> None:
    eff = store.resolve("navam_crew", "lead", AgentConfig(bash=False), has_skills=False)
    assert eff.bash.value is False and eff.bash_locked is None


def test_the_instance_limits_default_and_can_be_overridden(home) -> None:
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.max_active_instances.value == DEFAULT_MAX_ACTIVE
    assert eff.max_background_instances.value == DEFAULT_MAX_BACKGROUND
    eff = store.resolve(
        "navam_crew", "lead", AgentConfig(max_active_instances=9), has_skills=False
    )
    assert eff.max_active_instances == store.Resolved(value=9, source="stored")


def test_bash_timeout_defaults(home) -> None:
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.bash_timeout_seconds.value == DEFAULT_BASH_TIMEOUT


def test_the_built_in_summary_prompt_is_used_until_one_is_set(home) -> None:
    eff = store.resolve("navam_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.summarization_prompt.value == store.BUILTIN_SUMMARY_PROMPT
    eff = store.resolve(
        "navam_crew",
        "lead",
        AgentConfig(summarization_prompt="Be brief."),
        has_skills=False,
    )
    assert eff.summarization_prompt == store.Resolved(
        value="Be brief.", source="stored"
    )


def test_a_deprecated_model_is_said_to_be(home) -> None:
    add_connection(provider="openai", default=True, default_model="gpt-old")
    eff = store.resolve("me_crew", "lead", AgentConfig(), has_skills=False)
    assert eff.known_model and eff.model_deprecated
