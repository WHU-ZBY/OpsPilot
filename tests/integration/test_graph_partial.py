"""Integration tests: full spine run, single-node invoke, partial execution.

Covers docs/测试文档/01 TM-IT-01/02/03.
"""

from __future__ import annotations

from datetime import UTC, datetime

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph

from opspilot.agents.investigate import InvestigateState
from opspilot.models import ActionPlan, Evidence, Hypothesis, TriageResult
from opspilot.state import IncidentState

Graph = CompiledStateGraph[IncidentState, None, IncidentState, IncidentState]


async def test_full_spine_run_reaches_done(
    compiled_graph: Graph,
    initial_state: IncidentState,
    thread_config: RunnableConfig,
) -> None:
    result = await compiled_graph.ainvoke(initial_state, config=thread_config)

    assert result["status"] == "done"
    assert isinstance(result["triage"], TriageResult)
    assert result["triage"].is_noise is False
    assert len(result["evidence"]) == 2
    assert {e.source_type for e in result["evidence"]} == {"log", "metric"}
    assert result["investigation_rounds"] == 1
    assert result["token_spent"] == 50
    assert "scratchpad" not in result
    assert result["context"] is not None
    assert set(result["context"].retained) == {"goal", "constraints", "open_items"}
    assert isinstance(result["root_cause"], Hypothesis)
    assert result["root_cause"].id == "h-1-0"
    assert result["root_cause"].status == "selected"
    assert set(result["root_cause"].evidence_ids) == {
        e.evidence_id for e in result["evidence"]
    }
    assert result["plan_version"] == 1
    assert isinstance(result["plan"], ActionPlan)
    assert result["plan"].risk_level == "L0"
    assert result["approval"] is not None
    assert result["approval"].action == "approve"
    assert result["execution"] is not None
    assert result["execution"].status == "succeeded"
    assert result["verification"] is not None
    assert result["verification"].status == "recovered"
    assert result["audit_ref"] == "audit-inc-1"


async def test_single_node_invoke_investigate(compiled_graph: Graph) -> None:
    payload: InvestigateState = {
        "incident_id": "inc-1",
        "source": "logs",
        "query": "find OOM cause",
        "budget_tokens": 8000,
        "max_steps": 8,
    }

    out = await compiled_graph.nodes["investigate"].ainvoke(payload)

    assert len(out["evidence"]) == 1
    assert out["degraded_sources"] == []
    assert out["token_spent"] == 20


def test_single_node_invoke_triage(compiled_graph: Graph) -> None:
    out = compiled_graph.nodes["triage"].invoke({"incident_id": "inc-1"})

    assert isinstance(out["triage"], TriageResult)
    assert out["triage"].is_noise is False
    assert out["triage"].severity == "critical"
    assert out["status"] == "investigating"


async def test_single_node_invoke_diagnose_grounds_root_cause(
    compiled_graph: Graph,
) -> None:
    evidence = Evidence(
        evidence_id="ev-42",
        source_type="log",
        source_ref="fake://log/42",
        snippet="OOMKilled",
        ts=datetime(2026, 12, 13, 8, 0, tzinfo=UTC),
        confidence=0.8,
        agent="logs",
    )

    out = await compiled_graph.nodes["diagnose"].ainvoke(
        {"incident_id": "inc-1", "evidence": [evidence]}
    )

    assert isinstance(out["root_cause"], Hypothesis)
    assert out["root_cause"].evidence_ids == ["ev-42"]
    assert out["root_cause"].status == "selected"
    assert out["status"] == "diagnosed"
    assert out["token_spent"] == 10
    assert out["plan_version"] == 1


def test_single_node_invoke_plan(compiled_graph: Graph) -> None:
    out = compiled_graph.nodes["plan"].invoke({"incident_id": "inc-1", "plan_version": 1})

    assert isinstance(out["plan"], ActionPlan)
    assert out["plan"].action_id == "restart_service"
    assert out["plan"].risk_level == "L0"
    assert out["risk_level"] == "L0"


async def test_partial_execution_stops_after_investigate(
    compiled_graph: Graph,
    thread_config: RunnableConfig,
) -> None:
    compiled_graph.update_state(
        config=thread_config,
        values={"incident_id": "inc-1", "status": "investigating"},
        as_node="triage",
    )

    result = await compiled_graph.ainvoke(
        None, config=thread_config, interrupt_after="investigate"
    )

    assert result["status"] == "investigating"  # diagnose not reached
    assert len(result["evidence"]) == 2
    assert result["investigation_rounds"] == 1
    assert result.get("root_cause") is None
    assert result.get("context") is None
