"""Integration tests for diagnose gates and bounded replanning (T05).

Covers T05, docs/测试文档/01 TM-UT-10 and TM-IT-02-style graph loops.
"""

from __future__ import annotations

from datetime import UTC, datetime

from langchain_core.runnables import RunnableConfig

from opspilot.agents.compact import ContextCompactor
from opspilot.agents.diagnose import Diagnoser
from opspilot.agents.investigate import InvestigationConfig, Investigator
from opspilot.graph import SpineCompiledGraph, compile_graph
from opspilot.models import ContextState
from opspilot.state import IncidentState
from tests.mocks import (
    LOKI_QUERY_ARGS,
    PROM_QUERY_ARGS,
    FakeLogsSource,
    FakeMetricsSource,
    ModelScript,
    ScriptItem,
    decision_completion,
    diagnosis_from_prompt,
    make_diagnoser,
    make_gateway,
    readonly_registry,
)

FIXED_TS = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)


def _round_logs_decisions() -> list[ScriptItem]:
    return [
        decision_completion(
            "tool",
            tool="loki_query_range",
            args=LOKI_QUERY_ARGS,
            model="m-logs",
            tokens=5,
        ),
        decision_completion("finish", sufficient=True, model="m-logs", tokens=5),
    ]


def _round_metrics_decisions() -> list[ScriptItem]:
    return [
        decision_completion(
            "tool",
            tool="prom_query_range",
            args=PROM_QUERY_ARGS,
            model="m-triage",
            tokens=5,
        ),
        decision_completion("finish", sufficient=True, model="m-triage", tokens=5),
    ]


def _script_rounds(rounds: int, diagnose: list[ScriptItem]) -> ModelScript:
    return ModelScript(
        {
            "m-logs": _round_logs_decisions() * rounds,
            "m-triage": _round_metrics_decisions() * rounds,
            "m-diagnose": diagnose,
        }
    )


def _build_graph(
    script: ModelScript,
    *,
    logs: FakeLogsSource,
    metrics: FakeMetricsSource,
    compactor: ContextCompactor | None = None,
) -> tuple[SpineCompiledGraph, Diagnoser]:
    investigator: Investigator = Investigator(
        make_gateway(script),
        readonly_registry(logs=logs, metrics=metrics),
        InvestigationConfig(timeout_s=5.0),
        clock=lambda: FIXED_TS,
    )
    diagnoser = make_diagnoser(script)
    graph: SpineCompiledGraph = compile_graph(
        investigator=investigator,
        compactor=compactor,
        diagnoser=diagnoser,
    )
    return graph, diagnoser


def _config() -> RunnableConfig:
    return {"configurable": {"thread_id": "t1"}}


def _initial_state() -> IncidentState:
    return {"incident_id": "inc-1", "thread_id": "t1"}


async def test_low_confidence_replans_then_converges_with_version_trace() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource()
    script = _script_rounds(
        2,
        [
            diagnosis_from_prompt(confidence=0.4, need_more=True, tokens=10),
            diagnosis_from_prompt(confidence=0.9, tokens=10),
        ],
    )
    graph, _ = _build_graph(script, logs=logs, metrics=metrics)

    result = await graph.ainvoke(_initial_state(), config=_config())

    assert result["status"] == "done"
    assert result["plan_version"] == 2
    assert result["investigation_rounds"] == 2
    assert result["token_spent"] == 60
    assert len(result["evidence"]) == 2
    assert len(logs.calls) == 2
    assert len(metrics.calls) == 2
    root_cause = result.get("root_cause")
    assert root_cause is not None
    assert root_cause.id == "h-2-0"
    assert root_cause.status == "selected"
    assert root_cause.round == 2
    assert root_cause.confidence == 0.9
    hypotheses = result.get("hypotheses", [])
    assert {item.round for item in hypotheses} == {1, 2}
    plan = result.get("plan")
    assert plan is not None
    assert plan.plan_version == 2
    errors = result.get("errors", [])
    assert any(error.kind == "WARN_LOWCONF" for error in errors)
    assert script.pending("m-diagnose") == 0
    assert script.pending("m-logs") == 0
    assert script.pending("m-triage") == 0


async def test_low_confidence_escalates_after_round_cap_and_stops() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource()
    script = _script_rounds(
        3,
        [
            diagnosis_from_prompt(confidence=0.4, need_more=True, tokens=10),
            diagnosis_from_prompt(confidence=0.4, need_more=True, tokens=10),
            diagnosis_from_prompt(confidence=0.4, need_more=True, tokens=10),
        ],
    )
    graph, _ = _build_graph(script, logs=logs, metrics=metrics)

    result = await graph.ainvoke(_initial_state(), config=_config())

    assert result["status"] == "escalated"
    assert result.get("plan") is None
    assert result.get("execution") is None
    assert result.get("audit_ref") is None
    assert result["plan_version"] == 3
    assert result["investigation_rounds"] == 3
    assert result["token_spent"] == 90
    root_cause = result.get("root_cause")
    assert root_cause is not None
    assert root_cause.id == "h-3-0"
    assert root_cause.status == "candidate"
    assert root_cause.confidence == 0.4
    assert {item.round for item in result.get("hypotheses", [])} == {1, 2, 3}
    assert len(logs.calls) == 3
    assert len(metrics.calls) == 3
    low_confidence = [
        error for error in result.get("errors", []) if error.kind == "WARN_LOWCONF"
    ]
    assert len(low_confidence) == 3
    assert script.pending("m-diagnose") == 0


class _BrokenCompactor(ContextCompactor):
    def _build_context(self, state: IncidentState, compaction_count: int) -> ContextState:
        context = super()._build_context(state, compaction_count)
        return context.model_copy(update={"retained": {"goal": context.retained["goal"]}})


async def test_compact_validation_failure_escalates_and_stops_graph() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource()
    script = ModelScript(
        {
            "m-logs": _round_logs_decisions(),
            "m-triage": _round_metrics_decisions(),
        }
    )
    graph, _ = _build_graph(
        script,
        logs=logs,
        metrics=metrics,
        compactor=_BrokenCompactor(),
    )

    result = await graph.ainvoke(_initial_state(), config=_config())

    assert result["status"] == "escalated"
    assert result.get("root_cause") is None
    assert result.get("plan") is None
    errors = result.get("errors", [])
    assert len(errors) == 1
    assert errors[0].node == "compact"
    assert errors[0].kind == "ERR_INVALID"
    assert all(call["model"] != "m-diagnose" for call in script.calls)
