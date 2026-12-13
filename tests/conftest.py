"""Shared pytest fixtures and a minimal LangGraph scaffold graph (docs/测试文档/01)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from opspilot.state import Evidence, IncidentState
from tests.mocks import FakeStructuredModel


def make_evidence(evidence_id: str = "ev-1", confidence: float = 0.9) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        source_type="log",
        source_ref="fake://log/1",
        snippet="OutOfMemoryError",
        ts=datetime(2026, 12, 13, 8, 0, tzinfo=UTC),
        confidence=confidence,
        agent="logs",
    )


def _triage(_state: IncidentState) -> dict[str, object]:
    return {"status": "investigating"}


def _investigate(_state: IncidentState) -> dict[str, object]:
    return {"evidence": [make_evidence()], "investigation_rounds": 1, "token_spent": 100}


def _compact(_state: IncidentState) -> dict[str, object]:
    return {}


def _diagnose(_state: IncidentState) -> dict[str, object]:
    return {"status": "diagnosed"}


def build_scaffold_graph() -> StateGraph:
    """Linear scaffold: triage -> investigate -> compact -> diagnose (doc 04 §3)."""
    graph = StateGraph(IncidentState)
    graph.add_node("triage", _triage)
    graph.add_node("investigate", _investigate)
    graph.add_node("compact", _compact)
    graph.add_node("diagnose", _diagnose)
    graph.add_edge(START, "triage")
    graph.add_edge("triage", "investigate")
    graph.add_edge("investigate", "compact")
    graph.add_edge("compact", "diagnose")
    graph.add_edge("diagnose", END)
    return graph


@pytest.fixture
def initial_state() -> dict[str, object]:
    return {"incident_id": "inc-1", "thread_id": "t1"}


@pytest.fixture
def thread_config() -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": "t1"}}


@pytest.fixture
def compiled_graph() -> object:
    return build_scaffold_graph().compile(checkpointer=MemorySaver())


@pytest.fixture
def fake_model() -> FakeStructuredModel:
    return FakeStructuredModel({"root_cause": "memory leak", "confidence": 0.9})
