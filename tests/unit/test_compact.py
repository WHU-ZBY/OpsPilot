"""Unit tests for context compaction (T05; docs/测试文档/01 TM-UT-12)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from opspilot.agents.compact import (
    CompactionConfig,
    ContextCompactor,
    ContextValidationError,
    resolve_payload_ref,
    validate_context,
)
from opspilot.models import ContextState, Evidence, TriageResult
from opspilot.state import IncidentState

BASE_TS = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)


def _evidence(
    evidence_id: str,
    *,
    snippet: str = "OutOfMemoryError",
    offset_seconds: int = 0,
) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        source_type="log",
        source_ref=f"loki://{evidence_id}",
        snippet=snippet,
        ts=BASE_TS + timedelta(seconds=offset_seconds),
        confidence=0.8,
        agent="logs",
    )


def test_compact_over_budget_retains_constraints_and_payload_pointers() -> None:
    evidence = [
        _evidence(f"ev-{index}", snippet="X" * 480, offset_seconds=index)
        for index in range(10)
    ]
    state: IncidentState = {
        "incident_id": "inc-1",
        "triage": TriageResult(
            is_noise=False,
            severity="critical",
            rationale="valid alert",
            confidence=0.9,
        ),
        "evidence": evidence,
        "degraded_sources": ["metrics"],
    }
    compactor = ContextCompactor(CompactionConfig(token_budget=1000, threshold=0.8))

    out = compactor.compact(state)

    context = out.get("context")
    assert context is not None
    assert context.token_budget == 1000
    assert set(context.retained) == {"goal", "constraints", "open_items"}
    assert context.retained["goal"]
    assert context.retained["constraints"]
    assert context.retained["open_items"]
    assert context.evidence_ids == [item.evidence_id for item in evidence]
    assert context.payload_refs == [f"blob://evidence/{item.evidence_id}" for item in evidence]
    assert context.compaction_count == 1
    assert "XXXXXXXX" not in context.summary
    assert len(context.summary) <= 256
    for ref, item in zip(context.payload_refs, evidence, strict=True):
        assert resolve_payload_ref(state, ref) == item.snippet
    assert resolve_payload_ref(state, "blob://evidence/missing") is None


def test_compact_below_threshold_does_not_increment_compaction_count() -> None:
    compactor = ContextCompactor(CompactionConfig(token_budget=10000, threshold=0.8))
    state: IncidentState = {
        "incident_id": "inc-1",
        "evidence": [_evidence("ev-1", snippet="small")],
    }

    out = compactor.compact(state)

    context = out.get("context")
    assert context is not None
    assert context.compaction_count == 0
    assert context.retained["goal"]
    assert context.evidence_ids == ["ev-1"]
    assert compactor.route(out) == "diagnose"


def test_compact_accumulates_compaction_count_across_rounds() -> None:
    compactor = ContextCompactor(CompactionConfig(token_budget=100, threshold=0.8))
    evidence = [_evidence("ev-1", snippet="X" * 400)]
    first_state: IncidentState = {"incident_id": "inc-1", "evidence": evidence}

    first = compactor.compact(first_state).get("context")
    assert first is not None
    assert first.compaction_count == 1

    second_state: IncidentState = {
        "incident_id": "inc-1",
        "evidence": evidence,
        "context": first,
    }
    second = compactor.compact(second_state).get("context")
    assert second is not None
    assert second.compaction_count == 2


def test_validate_context_rejects_dropped_constraints() -> None:
    context = ContextState(
        token_budget=100,
        retained={"goal": "g", "open_items": "o"},
        evidence_ids=[],
        payload_refs=[],
    )

    with pytest.raises(ContextValidationError, match="constraints"):
        validate_context(context, [])


def test_validate_context_rejects_raw_snippet_in_summary() -> None:
    snippet = "raw-log-line-" + "x" * 64
    evidence = _evidence("ev-1", snippet=snippet)
    context = ContextState(
        token_budget=100,
        retained={"goal": "g", "constraints": "c", "open_items": "o"},
        summary=snippet,
        evidence_ids=["ev-1"],
        payload_refs=["blob://evidence/ev-1"],
    )

    with pytest.raises(ContextValidationError, match="raw"):
        validate_context(context, [evidence])


class _BrokenCompactor(ContextCompactor):
    def _build_context(self, state: IncidentState, compaction_count: int) -> ContextState:
        context = super()._build_context(state, compaction_count)
        return context.model_copy(update={"retained": {"goal": context.retained["goal"]}})


def test_compact_validation_failure_escalates() -> None:
    compactor = _BrokenCompactor()
    state: IncidentState = {"incident_id": "inc-1", "evidence": [_evidence("ev-1")]}

    out = compactor.compact(state)

    assert out.get("status") == "escalated"
    assert "context" not in out
    errors = out.get("errors", [])
    assert len(errors) == 1
    assert errors[0].kind == "ERR_INVALID"
    assert errors[0].node == "compact"
    assert compactor.route(out) == "escalated"
