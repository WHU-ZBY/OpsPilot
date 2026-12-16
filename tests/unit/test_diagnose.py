"""Unit tests for diagnosis fusion, grounding and bounded replanning.

Covers T05; docs/测试文档/01 TM-UT-09 and TM-UT-10.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from opspilot.agents.diagnose import (
    DiagnoseConfig,
    Diagnoser,
    GroundingError,
    validate_grounding,
)
from opspilot.models import Evidence, Hypothesis, TriageResult
from opspilot.models.gateway import ModelGateway, Span
from opspilot.state import IncidentState
from tests.mocks import (
    ModelScript,
    SleepRecorder,
    completion,
    diagnose_completion,
    gateway_settings,
)

FIXED_TS = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)


def _evidence(evidence_id: str, *, confidence: float = 0.8) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        source_type="log",
        source_ref=f"loki://{evidence_id}",
        snippet="OutOfMemoryError",
        ts=FIXED_TS,
        confidence=confidence,
        agent="logs",
    )


def _gateway(script: ModelScript, *, spans: list[Span] | None = None) -> ModelGateway:
    return ModelGateway(
        gateway_settings(model_max_retries=0, model_retry_base_delay_s=0.0),
        chat_fn=script,
        sleep=SleepRecorder(),
        on_span=spans.append if spans is not None else None,
    )


def _state(**overrides: Any) -> IncidentState:
    base: dict[str, Any] = {
        "incident_id": "inc-1",
        "thread_id": "t1",
        "triage": TriageResult(
            is_noise=False,
            severity="critical",
            rationale="valid alert",
            confidence=0.9,
        ),
        "evidence": [_evidence("ev-1"), _evidence("ev-2", confidence=0.6)],
        "investigation_rounds": 1,
        "token_spent": 0,
        "plan_version": 0,
    }
    base.update(overrides)
    return cast(IncidentState, base)


def test_validate_grounding_rejects_unknown_evidence_id() -> None:
    hypothesis = Hypothesis(
        id="h-1",
        statement="memory leak",
        confidence=0.8,
        evidence_ids=["ev-missing"],
    )

    with pytest.raises(GroundingError) as excinfo:
        validate_grounding([hypothesis], ["ev-1"])

    assert excinfo.value.code == "ERR_GROUNDING"


async def test_diagnose_rejects_ungrounded_root_cause() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [
                        {
                            "statement": "memory leak",
                            "confidence": 0.9,
                            "evidence_ids": ["ev-missing"],
                        }
                    ],
                    model="m-diagnose",
                    tokens=10,
                )
            ]
        }
    )
    diagnoser = Diagnoser(_gateway(script), DiagnoseConfig())

    out = await diagnoser.diagnose(_state())

    assert out.get("status") == "escalated"
    assert out.get("token_spent") == 10
    assert "root_cause" not in out
    errors = out.get("errors", [])
    assert len(errors) == 1
    assert errors[0].kind == "ERR_GROUNDING"
    assert diagnoser.route(out) == "escalated"


async def test_diagnose_rejects_ungrounded_candidate_but_keeps_grounded_root() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [
                        {
                            "statement": "memory leak",
                            "confidence": 0.9,
                            "evidence_ids": ["ev-1"],
                        },
                        {
                            "statement": "cache issue",
                            "confidence": 0.8,
                            "evidence_ids": ["ev-missing"],
                        },
                    ],
                    model="m-diagnose",
                    tokens=10,
                )
            ]
        }
    )
    diagnoser = Diagnoser(_gateway(script), DiagnoseConfig())

    out = await diagnoser.diagnose(_state())

    assert out.get("status") == "diagnosed"
    root_cause = out.get("root_cause")
    assert root_cause is not None
    assert root_cause.statement == "memory leak"
    assert root_cause.status == "selected"
    hypotheses = out.get("hypotheses")
    assert hypotheses is not None
    candidate = next(item for item in hypotheses if item.statement == "cache issue")
    assert candidate.status == "rejected"


async def test_diagnose_rejects_root_cause_without_citations() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [{"statement": "memory leak", "confidence": 0.9, "evidence_ids": []}],
                    model="m-diagnose",
                    tokens=10,
                )
            ]
        }
    )
    diagnoser = Diagnoser(_gateway(script), DiagnoseConfig())

    out = await diagnoser.diagnose(_state())

    assert out.get("status") == "escalated"
    errors = out.get("errors", [])
    assert len(errors) == 1
    assert errors[0].kind == "ERR_GROUNDING"


async def test_diagnose_sorts_hypotheses_and_selects_confident_root_cause() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [
                        {
                            "statement": "cache issue",
                            "confidence": 0.4,
                            "evidence_ids": ["ev-2"],
                        },
                        {
                            "statement": "memory leak",
                            "confidence": 0.9,
                            "evidence_ids": ["ev-1", "ev-2"],
                        },
                    ],
                    root_cause_index=1,
                    model="m-diagnose",
                    tokens=15,
                )
            ]
        }
    )
    spans: list[Span] = []
    diagnoser = Diagnoser(_gateway(script, spans=spans), DiagnoseConfig())

    out = await diagnoser.diagnose(_state())

    assert out.get("status") == "diagnosed"
    root_cause = out.get("root_cause")
    assert root_cause is not None
    assert root_cause.statement == "memory leak"
    assert root_cause.status == "selected"
    assert root_cause.evidence_ids == ["ev-1", "ev-2"]
    assert out.get("confidence") == 0.9
    hypotheses = out.get("hypotheses")
    assert hypotheses is not None
    assert [item.statement for item in hypotheses] == ["memory leak", "cache issue"]
    assert [item.id for item in hypotheses] == ["h-1-1", "h-1-0"]
    assert out.get("plan_version") == 1
    assert out.get("token_spent") == 15
    assert diagnoser.route(out) == "plan"
    assert script.calls[0]["model"] == "m-diagnose"
    assert script.calls[0]["response_format"]["json_schema"]["name"] == "DiagnoseDecision"
    assert len(spans) == 1
    assert spans[0].trace_id == "trace-inc-1"


async def test_diagnose_low_confidence_triggers_replan_and_increments_version() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [{"statement": "memory leak", "confidence": 0.4, "evidence_ids": ["ev-1"]}],
                    need_more=True,
                    model="m-diagnose",
                    tokens=12,
                )
            ]
        }
    )
    diagnoser = Diagnoser(
        _gateway(script),
        DiagnoseConfig(confidence_threshold=0.7, max_rounds=3, token_budget=1000),
    )

    out = await diagnoser.diagnose(
        _state(plan_version=1, investigation_rounds=2, token_spent=50)
    )

    assert out.get("status") == "investigating"
    assert out.get("plan_version") == 2
    root_cause = out.get("root_cause")
    assert root_cause is not None
    assert root_cause.status == "candidate"
    hypotheses = out.get("hypotheses")
    assert hypotheses is not None
    assert hypotheses[0].round == 2
    assert out.get("token_spent") == 12
    errors = out.get("errors", [])
    assert len(errors) == 1
    assert errors[0].kind == "WARN_LOWCONF"
    assert diagnoser.route(out) == "dispatcher"


async def test_diagnose_need_more_forces_replan_even_with_high_confidence() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [{"statement": "memory leak", "confidence": 0.95, "evidence_ids": ["ev-1"]}],
                    need_more=True,
                    model="m-diagnose",
                    tokens=10,
                )
            ]
        }
    )
    diagnoser = Diagnoser(_gateway(script), DiagnoseConfig(confidence_threshold=0.7))

    out = await diagnoser.diagnose(_state(investigation_rounds=1, token_spent=10))

    assert out.get("status") == "investigating"
    assert diagnoser.route(out) == "dispatcher"


async def test_diagnose_escalates_when_round_limit_reached() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [{"statement": "memory leak", "confidence": 0.4, "evidence_ids": ["ev-1"]}],
                    model="m-diagnose",
                    tokens=10,
                )
            ]
        }
    )
    diagnoser = Diagnoser(
        _gateway(script),
        DiagnoseConfig(confidence_threshold=0.7, max_rounds=3, token_budget=1000),
    )

    out = await diagnoser.diagnose(_state(investigation_rounds=3, token_spent=10))

    assert out.get("status") == "escalated"
    assert diagnoser.route(out) == "escalated"
    root_cause = out.get("root_cause")
    assert root_cause is not None
    assert root_cause.status == "candidate"
    errors = out.get("errors", [])
    assert len(errors) == 1
    assert errors[0].kind == "WARN_LOWCONF"


async def test_diagnose_escalates_when_token_budget_exhausted() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [{"statement": "memory leak", "confidence": 0.4, "evidence_ids": ["ev-1"]}],
                    model="m-diagnose",
                    tokens=10,
                )
            ]
        }
    )
    diagnoser = Diagnoser(
        _gateway(script),
        DiagnoseConfig(confidence_threshold=0.7, max_rounds=3, token_budget=100),
    )

    out = await diagnoser.diagnose(_state(investigation_rounds=1, token_spent=95))

    assert out.get("status") == "escalated"
    assert diagnoser.route(out) == "escalated"
    assert out.get("token_spent") == 10


async def test_confident_diagnosis_routes_plan_even_when_round_cap_reached() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                diagnose_completion(
                    [{"statement": "memory leak", "confidence": 0.9, "evidence_ids": ["ev-1"]}],
                    model="m-diagnose",
                    tokens=10,
                )
            ]
        }
    )
    diagnoser = Diagnoser(_gateway(script), DiagnoseConfig())

    out = await diagnoser.diagnose(
        _state(plan_version=1, investigation_rounds=5, token_spent=10)
    )

    assert out.get("status") == "diagnosed"
    assert out.get("plan_version") == 2
    assert diagnoser.route(out) == "plan"


async def test_diagnose_escalates_on_structured_output_failure() -> None:
    script = ModelScript(
        {
            "m-diagnose": [
                completion(content="not json", model="m-diagnose", tokens=2)
                for _ in range(5)
            ]
        }
    )
    diagnoser = Diagnoser(_gateway(script), DiagnoseConfig())

    out = await diagnoser.diagnose(_state())

    assert out.get("status") == "escalated"
    assert out.get("token_spent") == 10
    errors = out.get("errors", [])
    assert len(errors) == 1
    assert errors[0].kind == "ERR_STRUCT"
    assert diagnoser.route(out) == "escalated"
