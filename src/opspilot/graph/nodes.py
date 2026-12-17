"""Spine graph nodes — deterministic stubs with seams for later tickets (design 04 §3.10)."""

from __future__ import annotations

from opspilot.models import (
    ExecutionResult,
    TriageResult,
    VerificationResult,
)
from opspilot.state import IncidentState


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
    status = state.get("status")
    terminal = status if status in ("done", "escalated", "failed") else "done"
    return {"status": terminal, "audit_ref": f"audit-{incident_id}"}
