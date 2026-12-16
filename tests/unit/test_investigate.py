"""Unit tests for the investigation subgraph (T04; docs/测试文档/01 TM-IT-10)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from opspilot.agents.investigate import (
    InvestigateState,
    InvestigationConfig,
    Investigator,
    default_investigator,
)
from opspilot.models import TriageResult
from opspilot.models.gateway import ChatFn, ModelGateway, RawCompletion, Span
from opspilot.settings import Settings
from opspilot.state import IncidentState
from tests.mocks import (
    LOKI_QUERY_ARGS,
    PROM_QUERY_ARGS,
    FakeLogsSource,
    FakeMetricsSource,
    ModelScript,
    SleepRecorder,
    completion,
    decision_completion,
    gateway_settings,
    readonly_registry,
)

FIXED_TS = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)


def _settings() -> Settings:
    return gateway_settings(model_max_retries=0, model_retry_base_delay_s=0.0)


def _gateway(chat_fn: ChatFn, *, spans: list[Span] | None = None) -> ModelGateway:
    return ModelGateway(
        _settings(),
        chat_fn=chat_fn,
        sleep=SleepRecorder(),
        on_span=spans.append if spans is not None else None,
    )


def _logs_payload() -> InvestigateState:
    return {
        "incident_id": "inc-1",
        "thread_id": "t1",
        "source": "logs",
        "query": "find OOM cause",
        "budget_tokens": 8000,
        "max_steps": 8,
    }


async def test_investigate_react_loop_produces_evidence_contract() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource()
    script = ModelScript(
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
            ]
        }
    )
    spans: list[Span] = []
    investigator = Investigator(
        _gateway(script, spans=spans),
        readonly_registry(logs=logs, metrics=metrics),
        InvestigationConfig(timeout_s=5.0),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate(_logs_payload())

    assert set(out) == {"evidence", "degraded_sources", "investigation_rounds", "token_spent"}
    assert out["investigation_rounds"] == 1
    assert out["degraded_sources"] == []
    assert out["token_spent"] == 20
    evidence = out["evidence"]
    assert len(evidence) == 1
    ev = evidence[0]
    assert ev.source_type == "log"
    assert ev.agent == "logs"
    assert ev.source_ref.startswith("loki_query_range://")
    assert "OOM" in ev.source_ref
    assert "OutOfMemoryError" in ev.snippet
    assert ev.ts == FIXED_TS
    assert 0.0 <= ev.confidence <= 1.0
    assert ev.evidence_id.startswith("ev-")
    assert logs.calls == [
        {
            "query": LOKI_QUERY_ARGS["query"],
            "start": LOKI_QUERY_ARGS["start"],
            "end": LOKI_QUERY_ARGS["end"],
            "limit": 100,
        }
    ]
    assert metrics.calls == []
    assert len(spans) == 2
    assert all(span.trace_id == "trace-inc-1" for span in spans)
    assert [call["model"] for call in script.calls] == ["m-logs", "m-logs"]
    assert script.calls[0]["response_format"]["json_schema"]["name"] == "ReActDecision"
    second_prompt = script.calls[1]["messages"][0]["content"]
    assert "loki_query_range" in second_prompt
    assert "OutOfMemoryError" in second_prompt


async def test_investigate_metrics_branch_uses_metrics_tier() -> None:
    metrics = FakeMetricsSource()
    script = ModelScript(
        {
            "m-triage": [
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-triage",
                    tokens=7,
                ),
                decision_completion("finish", sufficient=True, model="m-triage", tokens=3),
            ]
        }
    )
    investigator = Investigator(
        _gateway(script),
        readonly_registry(metrics=metrics),
        InvestigationConfig(),
        clock=lambda: FIXED_TS,
    )
    payload: InvestigateState = {
        "incident_id": "inc-1",
        "source": "metrics",
        "query": "memory usage",
        "budget_tokens": 1000,
        "max_steps": 4,
    }

    out = await investigator.investigate(payload)

    assert out["token_spent"] == 10
    evidence = out["evidence"]
    assert len(evidence) == 1
    assert evidence[0].source_type == "metric"
    assert evidence[0].agent == "metrics"
    assert metrics.calls[0][0] == "query_range"
    assert metrics.calls[0][1]["step"] == "60s"
    assert script.calls[0]["model"] == "m-triage"


async def test_investigate_enforces_max_steps_hard_gate() -> None:
    logs = FakeLogsSource()
    script = ModelScript(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                )
            ]
        }
    )
    investigator = Investigator(
        _gateway(script),
        readonly_registry(logs=logs),
        InvestigationConfig(max_steps=1),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate({**_logs_payload(), "max_steps": 1})

    assert len(logs.calls) == 1
    assert out["token_spent"] == 10
    assert len(out["evidence"]) == 1
    assert out["degraded_sources"] == ["logs"]
    assert script.pending("m-logs") == 0


async def test_investigate_enforces_token_budget_hard_gate() -> None:
    logs = FakeLogsSource()
    script = ModelScript(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                    thought="step 1",
                ),
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                    thought="step 2",
                ),
            ]
        }
    )
    investigator = Investigator(
        _gateway(script),
        readonly_registry(logs=logs),
        InvestigationConfig(budget_tokens=15, max_steps=8),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate({**_logs_payload(), "budget_tokens": 15})

    assert len(logs.calls) == 1
    assert out["token_spent"] == 20
    assert len(out["evidence"]) == 1
    assert out["degraded_sources"] == ["logs"]
    assert script.pending("m-logs") == 0


async def test_investigate_rejects_tool_outside_source_scope() -> None:
    logs = FakeLogsSource()
    metrics = FakeMetricsSource()
    script = ModelScript(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                ),
                decision_completion("finish", sufficient=True, model="m-logs", tokens=10),
            ]
        }
    )
    investigator = Investigator(
        _gateway(script),
        readonly_registry(logs=logs, metrics=metrics),
        InvestigationConfig(),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate(_logs_payload())

    assert logs.calls == []
    assert metrics.calls == []
    assert out["evidence"] == []
    assert out["degraded_sources"] == []
    assert out["token_spent"] == 20
    assert script.pending("m-logs") == 0


async def test_investigate_degrades_on_tool_failure() -> None:
    logs = FakeLogsSource(fail=True)
    script = ModelScript(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=10,
                )
            ]
        }
    )
    investigator = Investigator(
        _gateway(script),
        readonly_registry(logs=logs),
        InvestigationConfig(),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate(_logs_payload())

    assert out["evidence"] == []
    assert out["degraded_sources"] == ["logs"]
    assert out["investigation_rounds"] == 1
    assert out["token_spent"] == 10
    assert len(logs.calls) == 1
    assert script.pending("m-logs") == 0


async def test_investigate_isolates_unexpected_model_exception() -> None:
    script = ModelScript({"m-logs": [RuntimeError("model exploded")]})
    investigator = Investigator(
        _gateway(script),
        readonly_registry(),
        InvestigationConfig(),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate(_logs_payload())

    assert out["evidence"] == []
    assert out["degraded_sources"] == ["logs"]
    assert out["investigation_rounds"] == 1
    assert out["token_spent"] == 0


class SlowChat:
    def __init__(self, delay_s: float) -> None:
        self.delay_s = delay_s

    async def __call__(self, **kwargs: Any) -> RawCompletion:
        del kwargs
        await asyncio.sleep(self.delay_s)
        return completion(content="{}", model="m-logs", tokens=1)


async def test_investigate_enforces_subgraph_timeout() -> None:
    investigator = Investigator(
        _gateway(SlowChat(1.0)),
        readonly_registry(),
        InvestigationConfig(timeout_s=0.05),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate(_logs_payload())

    assert out["evidence"] == []
    assert out["degraded_sources"] == ["logs"]
    assert out["investigation_rounds"] == 1
    assert out["token_spent"] == 0


def test_dispatch_fans_out_logs_and_metrics_with_contract() -> None:
    investigator = Investigator(
        _gateway(ModelScript({})),
        readonly_registry(),
        InvestigationConfig(budget_tokens=4321, max_steps=5),
    )
    triage = TriageResult(
        is_noise=False,
        severity="critical",
        rationale="valid alert",
        confidence=0.9,
    )
    state: IncidentState = {"incident_id": "inc-1", "thread_id": "t1", "triage": triage}

    sends = investigator.dispatch(state)

    assert len(sends) == 2
    assert [send.arg["source"] for send in sends] == ["logs", "metrics"]
    for send in sends:
        assert send.node == "investigate"
        assert send.arg["incident_id"] == "inc-1"
        assert send.arg["thread_id"] == "t1"
        assert send.arg["triage"] == triage
        assert send.arg["budget_tokens"] == 4321
        assert send.arg["max_steps"] == 5
        assert "inc-1" in str(send.arg["query"])
        assert "valid alert" in str(send.arg["query"])


def test_dispatch_single_agent_baseline_returns_one_send() -> None:
    investigator = Investigator(
        _gateway(ModelScript({})),
        readonly_registry(),
        InvestigationConfig(single_agent=True),
    )

    sends = investigator.dispatch({"incident_id": "inc-1", "thread_id": "t1"})

    assert len(sends) == 1
    assert sends[0].node == "investigate"
    assert sends[0].arg["source"] == "logs"
    assert "inc-1" in str(sends[0].arg["query"])


def test_default_investigator_maps_settings() -> None:
    settings = gateway_settings(
        investigation_single_agent=True,
        investigation_budget_tokens=1234,
        investigation_max_steps=3,
    )

    investigator = default_investigator(settings)
    sends = investigator.dispatch({"incident_id": "inc-1", "thread_id": "t1"})

    assert len(sends) == 1
    assert sends[0].arg["source"] == "logs"
    assert sends[0].arg["budget_tokens"] == 1234
    assert sends[0].arg["max_steps"] == 3
    multi = default_investigator(gateway_settings())
    assert len(multi.dispatch({"incident_id": "inc-1", "thread_id": "t1"})) == 2


async def test_investigate_stops_when_marginal_gain_is_zero() -> None:
    logs = FakeLogsSource()
    script = ModelScript(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=5,
                ),
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                    tokens=5,
                ),
            ]
        }
    )
    investigator = Investigator(
        _gateway(script),
        readonly_registry(logs=logs),
        InvestigationConfig(no_gain_limit=1, max_steps=8),
        clock=lambda: FIXED_TS,
    )

    out = await investigator.investigate(_logs_payload())

    assert len(logs.calls) == 2
    assert len(out["evidence"]) == 1
    assert out["degraded_sources"] == []
    assert out["token_spent"] == 10
    assert script.pending("m-logs") == 0
