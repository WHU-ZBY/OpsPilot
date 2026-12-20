"""Deterministic idempotency key derivation (design 04 §3.8; interface 03 §1.6)."""

from __future__ import annotations

from opspilot.state import IncidentState


def execution_attempt(state: IncidentState) -> int:
    """Derive the execution attempt from deterministic state (plan version)."""
    version = state.get("plan_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        plan = state.get("plan")
        version = plan.plan_version if plan is not None else 1
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return 1
    return version


def idempotency_key(incident_id: str, action_id: str, attempt: int) -> str:
    return f"{incident_id}:{action_id}:{attempt}"


def idempotency_key_for_state(state: IncidentState) -> str:
    plan = state.get("plan")
    if plan is None:
        raise ValueError("plan is required to derive idempotency key")
    return idempotency_key(
        state.get("incident_id", ""),
        plan.action_id,
        execution_attempt(state),
    )


__all__ = [
    "execution_attempt",
    "idempotency_key",
    "idempotency_key_for_state",
]
