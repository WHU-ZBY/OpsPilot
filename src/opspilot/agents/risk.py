"""Monotonic risk grading: L0 < L1 < L2, never downgrade (TM-UT-11; design 11 §7.3)."""

from __future__ import annotations

from opspilot.models import RiskLevel

RISK_ORDER: dict[RiskLevel, int] = {"L0": 0, "L1": 1, "L2": 2}

ACTION_RISK_FLOOR: dict[str, RiskLevel] = {
    "noop": "L0",
    "notify": "L0",
    "restart_service": "L1",
    "scale_service": "L1",
    "rollback_deployment": "L1",
    "delete_data": "L2",
    "drop_table": "L2",
}


def risk_rank(level: RiskLevel) -> int:
    return RISK_ORDER[level]


def max_risk(*levels: RiskLevel) -> RiskLevel:
    return max(levels, key=risk_rank)


def risk_floor(action_id: str) -> RiskLevel:
    return ACTION_RISK_FLOOR.get(action_id, "L1")


def grade_plan_risk(
    action_id: str,
    proposed: RiskLevel,
    *,
    previous: RiskLevel | None = None,
) -> RiskLevel:
    """Grade a plan: max(proposed, rule floor, previous) - downgrade attempts cannot lower."""
    levels: list[RiskLevel] = [proposed, risk_floor(action_id)]
    if previous is not None:
        levels.append(previous)
    return max_risk(*levels)


__all__ = [
    "ACTION_RISK_FLOOR",
    "RISK_ORDER",
    "grade_plan_risk",
    "max_risk",
    "risk_floor",
    "risk_rank",
]
