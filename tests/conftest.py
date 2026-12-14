"""Shared pytest fixtures backed by the real spine graph (docs/测试文档/01)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph

from opspilot.graph import compile_graph
from opspilot.models import Evidence
from opspilot.state import IncidentState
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


@pytest.fixture
def initial_state() -> IncidentState:
    return {"incident_id": "inc-1", "thread_id": "t1"}


@pytest.fixture
def thread_config() -> RunnableConfig:
    return {"configurable": {"thread_id": "t1"}}


@pytest.fixture
def compiled_graph() -> CompiledStateGraph[IncidentState, None, IncidentState, IncidentState]:
    return compile_graph()


@pytest.fixture
def fake_model() -> FakeStructuredModel:
    return FakeStructuredModel({"root_cause": "memory leak", "confidence": 0.9})
