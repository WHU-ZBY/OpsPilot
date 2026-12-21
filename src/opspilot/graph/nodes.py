"""Spine graph nodes — deterministic stubs with seams for later tickets (design 04 §3.10)."""

from __future__ import annotations

from opspilot.models import TriageResult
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
