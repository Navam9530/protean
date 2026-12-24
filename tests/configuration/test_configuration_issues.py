"""Whether this device is ready to run a family: the issues of protean.configuration."""

from protean.configuration import issues, store
from protean.configuration.schemas import AgentConfig
from protean.models import store as models_store
from protean.models.schemas import ApiKey, Connection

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
    models_store.add(
        Connection(
            id=models_store.new_id(),
            provider="anthropic",
            label="Work",
            credential=ApiKey(type="apiKey", key="sk-ant-secret"),
            default=True,
            default_model=model,
        )
    )


def test_no_connection_at_all_is_one_error_per_agent(home) -> None:
    found = issues.collect("navam_crew", FAMILY)
    assert {(i.agent_id, i.field) for i in found} == {
        ("lead", "connectionId"),
        ("builder", "connectionId"),
    }
    assert all(i.severity == "error" and i.kind == "settings" for i in found)


def test_a_default_model_settles_every_agent_at_once(home) -> None:
    default_connection()
    assert issues.collect("navam_crew", FAMILY) == []


def test_a_typed_model_without_a_context_window_is_an_error(home) -> None:
    default_connection(model="a-made-up-model")
    found = issues.collect("navam_crew", FAMILY)
    assert {(i.agent_id, i.field) for i in found} == {
        ("lead", "contextWindow"),
        ("builder", "contextWindow"),
    }


def test_setting_the_context_window_by_hand_clears_the_issue(home) -> None:
    default_connection(model="a-made-up-model")
    store.write("navam_crew", "lead", AgentConfig(context_window=50_000))
    store.write("navam_crew", "builder", AgentConfig(context_window=50_000))
    assert issues.collect("navam_crew", FAMILY) == []


def test_a_deleted_connection_is_an_error_even_with_everything_else_set(home) -> None:
    default_connection()  # "builder" has nothing of its own: it is fully covered by this
    store.write(
        "navam_crew",
        "lead",
        AgentConfig(
            connection_id=models_store.new_id(), model="m", context_window=50_000
        ),
    )
    found = {(i.agent_id, i.field) for i in issues.collect("navam_crew", FAMILY)}
    assert found == {("lead", "connectionId")}
