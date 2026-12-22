"""Domain → API response view builders shared by routes."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from opspilot.api.schemas import (
    ActionExecutionView,
    AlertView,
    ApprovalView,
    EvidenceView,
    HypothesisView,
    IncidentView,
    PlanView,
)
from opspilot.executor.store import ExecutionRecord
from opspilot.models import (
    ActionPlan,
    Evidence,
    Hypothesis,
    plan_id_for,
)
from opspilot.models.ingest import AlertRecord, IncidentRow
from opspilot.storage.approvals import ApprovalRecord


def alert_view(record: AlertRecord) -> AlertView:
    return AlertView(
        id=int(record.id or 0),
        fingerprint=record.fingerprint,
        service=record.service,
        metric=record.metric,
        severity=record.severity,
        labels=dict(record.labels),
        status=record.status,
        first_seen=record.first_seen,
        last_seen=record.last_seen,
        count=record.count,
        raw_ref=record.raw_ref,
    )


def incident_view(row: IncidentRow) -> IncidentView:
    return IncidentView(
        incident_id=row.id,
        title=row.title or f"incident {row.id}",
        status=row.status,
        risk_level=row.risk_level,
        severity=row.severity,
        root_cause_id=row.root_cause_id,
        thread_id=row.thread_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def approval_view(record: ApprovalRecord) -> ApprovalView:
    return ApprovalView(
        id=record.id,
        incident_id=record.incident_id,
        plan_id=record.plan_id,
        status=record.status,
        risk_level=record.risk_level,
        version=record.version,
        decided_by=record.decided_by,
        decision=record.decision,
        decision_payload=record.decision_payload,
        sla_deadline=record.sla_deadline,
        next_check_at=record.next_check_at,
        created_at=record.created_at,
        decided_at=record.decided_at,
    )


def evidence_views(incident_id: str, evidence: Sequence[Evidence]) -> list[EvidenceView]:
    return [
        EvidenceView(
            evidence_id=item.evidence_id,
            incident_id=incident_id,
            source_type=item.source_type,
            source_ref=item.source_ref,
            snippet=item.snippet,
            ts=item.ts,
            confidence=item.confidence,
            agent=item.agent,
            payload_ref=item.payload_ref,
        )
        for item in evidence
    ]


def hypothesis_views(
    incident_id: str,
    hypotheses: Sequence[Hypothesis],
    *,
    created_at: datetime,
) -> list[HypothesisView]:
    return [
        HypothesisView(
            id=item.id,
            incident_id=incident_id,
            round=item.round,
            statement=item.statement,
            confidence=item.confidence,
            evidence_ids=list(item.evidence_ids),
            status=item.status,
            created_at=created_at,
        )
        for item in hypotheses
    ]


def plan_view(
    incident_id: str,
    plan: ActionPlan,
    *,
    root_cause_id: str | None,
    created_at: datetime,
) -> PlanView:
    return PlanView(
        id=plan_id_for(incident_id, plan.plan_version),
        incident_id=incident_id,
        root_cause_id=root_cause_id,
        plan_version=plan.plan_version,
        action_id=plan.action_id,
        params=dict(plan.params),
        risk_level=plan.risk_level,
        dry_run_ok=plan.dry_run_ok,
        status=plan.status,
        created_at=created_at,
    )


def execution_view(record: ExecutionRecord) -> ActionExecutionView:
    return ActionExecutionView(
        id=record.id,
        plan_id=record.plan_id,
        incident_id=record.incident_id,
        idempotency_key=record.idempotency_key,
        attempt=record.attempt,
        action_id=record.action_id,
        status=record.status,
        result=dict(record.result),
        started_at=record.started_at,
        finished_at=record.finished_at,
    )


__all__ = [
    "alert_view",
    "approval_view",
    "evidence_views",
    "execution_view",
    "hypothesis_views",
    "incident_view",
    "plan_view",
]
