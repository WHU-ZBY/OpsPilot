"""Agent runtime state and reducers (design 04 §2)."""

from __future__ import annotations

import operator
from collections.abc import Sequence
from typing import Annotated, Literal, TypedDict

from opspilot.models import (
    ActionPlan,
    AlertEvent,
    ApprovalDecision,
    ContextState,
    Evidence,
    ExecutionResult,
    Hypothesis,
    NodeError,
    RetrospectiveReport,
    RiskLevel,
    TriageResult,
    VerificationResult,
)


def merge_evidence(left: Sequence[Evidence], right: Sequence[Evidence]) -> list[Evidence]:
    """Deduplicate by evidence_id (left wins), order by ts asc, cap 200 (design 04 §2.2)."""
    by_id: dict[str, Evidence] = {e.evidence_id: e for e in left}
    for e in right:
        by_id.setdefault(e.evidence_id, e)
    merged = sorted(by_id.values(), key=lambda e: e.ts)
    if len(merged) > 200:
        merged = sorted(merged, key=lambda e: (e.confidence, e.ts), reverse=True)[:200]
    return merged


def merge_sources(left: Sequence[str], right: Sequence[str]) -> list[str]:
    """Union of source names (design 04 §2.2)."""
    return sorted(set(left) | set(right))


IncidentStatus = Literal[
    "triage",
    "investigating",
    "diagnosed",
    "awaiting_approval",
    "executing",
    "verifying",
    "done",
    "escalated",
    "failed",
]


class IncidentState(TypedDict, total=False):
    """Full incident state carried across graph nodes and checkpoints (design 04 §2.2)."""

    incident_id: str
    thread_id: str
    alert_ids: list[str]
    alert: AlertEvent | None
    state_version: int

    triage: TriageResult | None
    evidence: Annotated[list[Evidence], merge_evidence]
    investigation_rounds: Annotated[int, operator.add]
    token_spent: Annotated[int, operator.add]
    degraded_sources: Annotated[list[str], merge_sources]

    hypotheses: list[Hypothesis]
    root_cause: Hypothesis | None
    confidence: float
    plan_version: int

    context: ContextState | None
    memory_refs: list[str]

    plan: ActionPlan | None
    risk_level: RiskLevel | None
    approval: ApprovalDecision | None

    execution: ExecutionResult | None
    verification: VerificationResult | None

    status: IncidentStatus
    errors: Annotated[list[NodeError], operator.add]
    audit_ref: str | None
    report: RetrospectiveReport | None


__all__ = [
    "Evidence",
    "IncidentState",
    "IncidentStatus",
    "merge_evidence",
    "merge_sources",
]
