"""Integration tests: full run and LangGraph partial execution (docs/测试文档/01 TM-IT-02/03)."""

from __future__ import annotations


def test_full_scaffold_run(compiled_graph, initial_state, thread_config) -> None:
    result = compiled_graph.invoke(initial_state, config=thread_config)

    assert result["status"] == "diagnosed"
    assert len(result["evidence"]) == 1
    assert result["investigation_rounds"] == 1
    assert result["token_spent"] == 100


def test_single_node_invoke(compiled_graph) -> None:
    out = compiled_graph.nodes["investigate"].invoke({"incident_id": "inc-1"})

    assert len(out["evidence"]) == 1
    assert out["investigation_rounds"] == 1


def test_partial_execution_stops_after_investigate(compiled_graph, thread_config) -> None:
    compiled_graph.update_state(
        config=thread_config,
        values={"incident_id": "inc-1", "status": "investigating"},
        as_node="triage",
    )

    result = compiled_graph.invoke(None, config=thread_config, interrupt_after="investigate")

    assert result["status"] == "investigating"  # diagnose not reached
    assert len(result["evidence"]) == 1
