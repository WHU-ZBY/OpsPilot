"""Integration tests: parallel Send fan-out, failure isolation, baseline switch.

Covers T04, docs/测试文档/01 TM-IT-10 and TM-UT-01 merge reuse.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from langchain_core.runnables import RunnableConfig

from opspilot.agents.investigate import InvestigationConfig, Investigator
from opspilot.graph import SpineCompiledGraph, compile_graph
from opspilot.models.gateway import ChatFn, ModelGateway
from opspilot.state import IncidentState
from tests.mocks import (
    LOKI_QUERY_ARGS,
    PROM_QUERY_ARGS,
    FakeLogsSource,
    FakeMetricsSource,
    ModelScript,
    ScriptItem,
    SleepRecorder,
    decision_completion,
    diagnosis_from_prompt,
    gateway_settings,
    make_diagnoser,
    readonly_registry,
)

FIXED_TS = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)


def _gateway(chat_fn: ChatFn) -> ModelGateway:
    return ModelGateway(
        gateway_settings(model_max_retries=0, model_retry_base_delay_s=0.0),
        chat_fn=chat_fn,
        sleep=SleepRecorder(),
    )


def _investigator(
    script: ModelScript,
    *,
    logs: FakeLogsSource | None = None,
    metrics: FakeMetricsSource | None = None,
    config: InvestigationConfig | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Investigator:
    return Investigator(
        _gateway(script),
        readonly_registry(logs=logs, metrics=metrics),
        config if config is not None else InvestigationConfig(timeout_s=5.0),
        clock=clock if clock is not None else (lambda: FIXED_TS),
    )


def _config() -> RunnableConfig:
    return {"configurable": {"thread_id": "t1"}}


def _initial_state() -> IncidentState:
    return {"incident_id": "inc-1", "thread_id": "t1"}


def _script(scripts: Mapping[str, Sequence[ScriptItem]]) -> ModelScript:
    return ModelScript({**scripts, "m-diagnose": [diagnosis_from_prompt()]})


async def test_parallel_investigation_merges_evidence_tokens_and_hides_scratchpad() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource()
    script = _script(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                ),
                decision_completion("finish", sufficient=True, model="m-logs", tokens=5),
            ],
            "m-triage": [
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-triage",
                    tokens=8,
                ),
                decision_completion("finish", sufficient=True, model="m-triage", tokens=2),
            ],
        }
    )
    graph: SpineCompiledGraph = compile_graph(
        investigator=_investigator(script, logs=logs, metrics=metrics),
        diagnoser=make_diagnoser(script),
    )

    result = await graph.ainvoke(_initial_state(), config=_config())

    assert result["status"] == "done"
    assert result["investigation_rounds"] == 1
    assert result["token_spent"] == 35
    assert not result.get("degraded_sources")
    evidence = result["evidence"]
    assert len(evidence) == 2
    assert {ev.source_type for ev in evidence} == {"log", "metric"}
    assert {ev.agent for ev in evidence} == {"logs", "metrics"}
    assert [ev.ts for ev in evidence] == sorted(ev.ts for ev in evidence)
    assert len({ev.evidence_id for ev in evidence}) == 2
    assert "scratchpad" not in result
    assert "step" not in result
    assert len(logs.calls) == 1
    assert len(metrics.calls) == 1


async def test_single_source_failure_degrades_and_partial_evidence_survives() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource(fail=True)
    script = _script(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                ),
                decision_completion("finish", sufficient=True, model="m-logs", tokens=5),
            ],
            "m-triage": [
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-triage",
                    tokens=8,
                ),
            ],
        }
    )
    graph: SpineCompiledGraph = compile_graph(
        investigator=_investigator(script, logs=logs, metrics=metrics),
        diagnoser=make_diagnoser(script),
    )

    result = await graph.ainvoke(_initial_state(), config=_config())

    assert result["status"] == "done"
    assert result["degraded_sources"] == ["metrics"]
    assert result["investigation_rounds"] == 1
    assert result["token_spent"] == 33
    evidence = result["evidence"]
    assert len(evidence) == 1
    assert evidence[0].source_type == "log"
    assert evidence[0].agent == "logs"
    assert len(logs.calls) == 1
    assert len(metrics.calls) == 1
    assert script.pending("m-triage") == 0


async def test_source_exception_degrades_without_blocking_other_source() -> None:
    logs = FakeLogsSource()
    script = _script(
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
            "m-triage": [RuntimeError("metrics model exploded")],
        }
    )
    graph: SpineCompiledGraph = compile_graph(
        investigator=_investigator(script, logs=logs),
        diagnoser=make_diagnoser(script),
    )

    result = await graph.ainvoke(_initial_state(), config=_config())

    assert result["status"] == "done"
    assert result["degraded_sources"] == ["metrics"]
    assert result["token_spent"] == 30
    assert len(result["evidence"]) == 1
    assert result["evidence"][0].agent == "logs"


async def test_single_agent_baseline_merges_dedupes_and_sorts() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource()
    times = iter(
        [
            FIXED_TS,
            FIXED_TS + timedelta(seconds=1),
            FIXED_TS + timedelta(seconds=2),
        ]
    )
    script = _script(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                ),
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                ),
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                ),
                decision_completion("finish", sufficient=True, model="m-logs", tokens=10),
            ]
        }
    )
    investigator = _investigator(
        script,
        logs=logs,
        metrics=metrics,
        config=InvestigationConfig(single_agent=True, timeout_s=5.0),
        clock=lambda: next(times),
    )
    graph: SpineCompiledGraph = compile_graph(
        investigator=investigator,
        diagnoser=make_diagnoser(script),
    )

    result = await graph.ainvoke(_initial_state(), config=_config())

    assert result["status"] == "done"
    assert result["investigation_rounds"] == 1
    assert result["token_spent"] == 50
    assert not result.get("degraded_sources")
    evidence = result["evidence"]
    assert len(evidence) == 2
    assert [ev.source_type for ev in evidence] == ["log", "metric"]
    assert [ev.ts for ev in evidence] == [
        FIXED_TS,
        FIXED_TS + timedelta(seconds=1),
    ]
    assert len(logs.calls) == 2
    assert len(metrics.calls) == 1
    assert script.pending("m-logs") == 0
