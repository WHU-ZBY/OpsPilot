"""Shared pytest fixtures backed by the real spine graph (docs/测试文档/01)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph

from opspilot.agents.investigate import InvestigationConfig, Investigator
from opspilot.graph import compile_graph
from opspilot.models import Evidence
from opspilot.models.gateway import ModelGateway
from opspilot.state import IncidentState
from tests.mocks import (
    LOKI_QUERY_ARGS,
    PROM_QUERY_ARGS,
    FakeStructuredModel,
    ModelScript,
    SleepRecorder,
    decision_completion,
    gateway_settings,
    readonly_registry,
)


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


def default_investigation_script() -> ModelScript:
    return ModelScript(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                ),
                decision_completion("finish", sufficient=True, model="m-logs", tokens=10),
            ],
            "m-triage": [
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-triage",
                    tokens=10,
                ),
                decision_completion("finish", sufficient=True, model="m-triage", tokens=10),
            ],
        }
    )


@pytest.fixture
def initial_state() -> IncidentState:
    return {"incident_id": "inc-1", "thread_id": "t1"}


@pytest.fixture
def thread_config() -> RunnableConfig:
    return {"configurable": {"thread_id": "t1"}}


@pytest.fixture
def fake_investigator() -> Investigator:
    gateway = ModelGateway(
        gateway_settings(model_max_retries=0, model_retry_base_delay_s=0.0),
        chat_fn=default_investigation_script(),
        sleep=SleepRecorder(),
    )
    return Investigator(
        gateway,
        readonly_registry(),
        InvestigationConfig(timeout_s=5.0),
    )


@pytest.fixture
def compiled_graph(
    fake_investigator: Investigator,
) -> CompiledStateGraph[IncidentState, None, IncidentState, IncidentState]:
    return compile_graph(investigator=fake_investigator)


@pytest.fixture
def fake_model() -> FakeStructuredModel:
    return FakeStructuredModel({"root_cause": "memory leak", "confidence": 0.9})
