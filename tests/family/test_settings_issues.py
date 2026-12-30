"""Whether this device is ready to run a family: the issues of the runtime settings."""

from protean.family import settings as settings_store
from protean.family.settings import AgentConfig
from protean.providers import catalogue
from protean.providers import connections as connections_store
from protean.providers.schemas import ApiKey, Connection
from protean.runtime import agent_info

FAMILY = {
    "agents": {
        "id": "lead",
        "name": "Lead",
        "description": "...",
        "skills": [],
        "sub-agents": [
            {"id": "builder", "name": "Builder", "description": "...", "skills": []}
        ],
    }
}


def default_connection(model: str = "claude-fable-5-2") -> None:
    connections_store.add(
        Connection(
            id=connections_store.new_id(),
            provider="anthropic",
            label="Work",
            credential=ApiKey(type="apiKey", key="sk-ant-secret"),
            default=True,
            default_model=model,
        )
    )


def write(agent_id: str, cfg: AgentConfig) -> None:
    settings_store.write("draft", "navam_crew", ["lead", "builder"], {agent_id: cfg})


def test_no_connection_at_all_is_one_error_per_agent(home) -> None:
    found = agent_info.issues("draft", "navam_crew", FAMILY)
    assert {(i.agent_id, i.field) for i in found} == {
        ("lead", "connectionId"),
        ("builder", "connectionId"),
    }
    assert all(i.severity == "error" and i.kind == "settings" for i in found)


def test_a_default_model_settles_every_agent_at_once(home) -> None:
    default_connection()
    assert agent_info.issues("draft", "navam_crew", FAMILY) == []


def test_a_typed_model_without_a_context_window_is_an_error(home) -> None:
    default_connection(model="a-made-up-model")
    found = agent_info.issues("draft", "navam_crew", FAMILY)
    assert {(i.agent_id, i.field) for i in found} == {
        ("lead", "contextWindow"),
        ("builder", "contextWindow"),
    }


def test_setting_the_context_window_by_hand_clears_the_issue(home) -> None:
    default_connection(model="a-made-up-model")
    write("lead", AgentConfig(context_window=50_000))
    write("builder", AgentConfig(context_window=50_000))
    assert agent_info.issues("draft", "navam_crew", FAMILY) == []


def test_a_deleted_connection_is_an_error_even_with_everything_else_set(home) -> None:
    default_connection()  # "builder" has nothing of its own: it is fully covered by this
    write(
        "lead",
        AgentConfig(
            connection_id=connections_store.new_id(), model="m", context_window=50_000
        ),
    )
    found = {
        (i.agent_id, i.field) for i in agent_info.issues("draft", "navam_crew", FAMILY)
    }
    assert found == {("lead", "connectionId")}


def test_numbers_out_of_range_are_issues_on_their_fields(home) -> None:
    default_connection()
    write(
        "lead",
        AgentConfig(
            compaction_pct=500,
            tool_budget_pct=0,
            max_active_instances=2,
            max_background_instances=3,
            bash_timeout_seconds=0,
        ),
    )
    found = agent_info.issues("draft", "navam_crew", FAMILY)
    assert {i.field for i in found} == {
        "compactionPct",
        "toolBudgetPct",
        "maxBackgroundInstances",
        "bashTimeoutSeconds",
    }


def test_a_model_that_cannot_call_tools_is_an_error_where_tools_are_given(
    home, monkeypatch
) -> None:
    default_connection()
    known = catalogue.find("anthropic", "claude-fable-5-2")
    assert known
    monkeypatch.setattr(
        catalogue, "find", lambda *_: known.model_copy(update={"tools": False})
    )
    write("builder", AgentConfig(bash=False))  # nothing left that needs tools
    found = agent_info.issues("draft", "navam_crew", FAMILY)
    assert [(i.agent_id, i.field) for i in found] == [("lead", "model")]
    assert "cannot call tools" in found[0].message
