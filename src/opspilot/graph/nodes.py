"""Spine graph nodes — deterministic stubs with seams for later tickets (design 04 §3.10)."""

from __future__ import annotations

from typing import Literal

from opspilot.ingest.triage import classify_triage
from opspilot.state import IncidentState


def ingest(state: IncidentState) -> IncidentState:
    return {"status": "triage", "state_version": state.get("state_version", 0) + 1}


def triage(state: IncidentState) -> IncidentState:
    result = classify_triage(state.get("alert"))
    return {
        "triage": result,
        "status": "done" if result.is_noise else "investigating",
    }


def route_triage(state: IncidentState) -> Literal["dispatcher", "done"]:
    result = state.get("triage")
    if result is not None and result.is_noise:
        return "done"
    return "dispatcher"


__all__ = ["ingest", "route_triage", "triage"]
