"""Shared pytest fixtures backed by the real spine graph (docs/测试文档/01)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph

from opspilot.agents.diagnose import Diagnoser
from opspilot.agents.investigate import InvestigationConfig, Investigator
from opspilot.graph import compile_graph
from opspilot.models import Evidence
from opspilot.state import IncidentState
from tests.mocks import (
    LOKI_QUERY_ARGS,
    PROM_QUERY_ARGS,
    FakeStructuredModel,
    ModelScript,
    decision_completion,
    diagnosis_from_prompt,
    make_diagnoser,
    make_gateway,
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


def default_model_script() -> ModelScript:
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
            "m-diagnose": [diagnosis_from_prompt(tokens=10)],
        }
    )


@pytest.fixture
def initial_state() -> IncidentState:
    return {"incident_id": "inc-1", "thread_id": "t1"}


@pytest.fixture
def thread_config() -> RunnableConfig:
    return {"configurable": {"thread_id": "t1"}}


@pytest.fixture
def model_script() -> ModelScript:
    return default_model_script()


@pytest.fixture
def fake_investigator(model_script: ModelScript) -> Investigator:
    return Investigator(
        make_gateway(model_script),
        readonly_registry(),
        InvestigationConfig(timeout_s=5.0),
    )


@pytest.fixture
def fake_diagnoser(model_script: ModelScript) -> Diagnoser:
    return make_diagnoser(model_script)


@pytest.fixture
def compiled_graph(
    fake_investigator: Investigator,
    fake_diagnoser: Diagnoser,
) -> CompiledStateGraph[IncidentState, None, IncidentState, IncidentState]:
    return compile_graph(
        investigator=fake_investigator,
        diagnoser=fake_diagnoser,
    )


@pytest.fixture
def fake_model() -> FakeStructuredModel:
    return FakeStructuredModel({"root_cause": "memory leak", "confidence": 0.9})
