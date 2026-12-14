"""Spine graph nodes — deterministic stubs with seams for later tickets (design 04 §3.10)."""

from __future__ import annotations

from datetime import UTC, datetime

from opspilot.models import (
    ActionPlan,
    ApprovalDecision,
    ContextState,
    Evidence,
    ExecutionResult,
    Hypothesis,
    TriageResult,
    VerificationResult,
)
from opspilot.state import IncidentState

STUB_TS = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)


def ingest(state: IncidentState) -> IncidentState:
    return {"status": "triage", "state_version": state.get("state_version", 0) + 1}


def triage(state: IncidentState) -> IncidentState:
    return {
        "triage": TriageResult(
            is_noise=False,
            severity="critical",
            rationale="stub triage: valid alert",
            confidence=0.9,
        ),
        "status": "investigating",
    }


def dispatcher(state: IncidentState) -> IncidentState:
    return {}


def investigate(state: IncidentState) -> IncidentState:
    incident_id = state.get("incident_id", "inc-1")
    evidence = Evidence(
        evidence_id=f"{incident_id}-ev-1",
        source_type="log",
        source_ref="fake://log/1",
        snippet="OutOfMemoryError",
        ts=STUB_TS,
        confidence=0.9,
        agent="logs",
    )
    return {"evidence": [evidence], "investigation_rounds": 1, "token_spent": 100}


def compact(state: IncidentState) -> IncidentState:
    evidence_ids = [e.evidence_id for e in state.get("evidence", [])]
    return {
        "context": ContextState(
            token_budget=8000,
            retained={"objective": "find root cause"},
            summary="stub compacted context",
            evidence_ids=evidence_ids,
        )
    }


def diagnose(state: IncidentState) -> IncidentState:
    evidence_ids = [e.evidence_id for e in state.get("evidence", [])]
    root_cause = Hypothesis(
        id="h-stub-1",
        statement="memory leak in service (stub)",
        confidence=0.9,
        evidence_ids=evidence_ids,
        status="selected",
    )
    return {
        "hypotheses": [root_cause],
        "root_cause": root_cause,
        "confidence": root_cause.confidence,
        "plan_version": 1,
        "status": "diagnosed",
    }


def plan(state: IncidentState) -> IncidentState:
    action_plan = ActionPlan(
        action_id="restart_service",
        params={"service": "svc-a"},
        risk_level="L0",
        dry_run_ok=True,
        plan_version=state.get("plan_version", 1),
    )
    return {"plan": action_plan, "risk_level": action_plan.risk_level}


def gate(state: IncidentState) -> IncidentState:
    plan = state.get("plan")
    if plan is not None:
        plan = plan.model_copy(update={"status": "approved"})
    approval = ApprovalDecision(action="approve", by="auto", ts=STUB_TS)
    return {"plan": plan, "approval": approval, "status": "executing"}


def execute(state: IncidentState) -> IncidentState:
    plan = state.get("plan")
    action_id = plan.action_id if plan is not None else "stub-action"
    incident_id = state.get("incident_id", "inc-1")
    return {
        "execution": ExecutionResult(
            status="succeeded",
            action_id=action_id,
            attempt=1,
            idempotency_key=f"{incident_id}:{action_id}:1",
        ),
        "status": "verifying",
    }


def verify(state: IncidentState) -> IncidentState:
    return {
        "verification": VerificationResult(status="recovered", detail="stub verification"),
        "status": "done",
    }


def finalize(state: IncidentState) -> IncidentState:
    incident_id = state.get("incident_id", "inc-1")
    return {"status": "done", "audit_ref": f"audit-{incident_id}"}
