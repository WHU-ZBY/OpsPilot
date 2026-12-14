"""Unit tests for state reducers (docs/测试文档/01 TM-UT-01/03)."""

from datetime import UTC, datetime, timedelta

from langgraph.graph import END, START, StateGraph

from opspilot.state import Evidence, IncidentState, merge_evidence, merge_sources
from tests.mocks import logs_update, metrics_update


def _ev(evidence_id: str, confidence: float, offset_seconds: int) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        source_type="log",
        source_ref="fake://log/1",
        snippet="s",
        ts=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=offset_seconds),
        confidence=confidence,
        agent="logs",
    )


def test_merge_evidence_dedup_and_order() -> None:
    left = [_ev("a", 0.5, 1), _ev("b", 0.9, 2)]
    right = [_ev("a", 0.8, 3), _ev("c", 0.7, 0)]

    merged = merge_evidence(left, right)

    assert [e.evidence_id for e in merged] == ["c", "a", "b"]
    assert {e.evidence_id: e.confidence for e in merged}["a"] == 0.5  # left wins on duplicate


def test_merge_evidence_caps_at_200() -> None:
    many = [_ev(f"e{i}", i / 250, i) for i in range(250)]

    merged = merge_evidence([], many)

    assert len(merged) == 200
    assert merged[0].confidence >= merged[-1].confidence  # capped, sorted by confidence desc


def test_merge_sources_union() -> None:
    assert merge_sources(["logs"], ["metrics", "logs"]) == ["logs", "metrics"]


def test_operator_add_reducers_accumulate_parallel_updates() -> None:
    graph: StateGraph[IncidentState, None, IncidentState, IncidentState] = StateGraph(
        IncidentState
    )
    graph.add_node("logs", logs_update)
    graph.add_node("metrics", metrics_update)
    graph.add_edge(START, "logs")
    graph.add_edge(START, "metrics")
    graph.add_edge("logs", END)
    graph.add_edge("metrics", END)

    out = graph.compile().invoke({"incident_id": "inc-1"})

    assert out["investigation_rounds"] == 2
    assert out["token_spent"] == 150
