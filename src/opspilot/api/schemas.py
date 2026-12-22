"""Request/response schemas for the minimal API (interface 01 §5.2, 02 §2-3)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from opspilot.models import ActionPlan, ApprovalDecision, Hypothesis, RiskLevel, Severity
from opspilot.models.ingest import (
    AlertEvent,
    IngestRequest,
    IngestResponse,
    IngestResult,
    IngestSummary,
)


class IncidentView(BaseModel):
    incident_id: str
    title: str
    status: str
    risk_level: RiskLevel | None
    severity: Severity | None
    root_cause_id: str | None
    thread_id: str
    created_at: datetime
    updated_at: datetime


class IncidentSummary(BaseModel):
    rounds: int
    evidence_count: int
    token_spent: int
    confidence: float


class IncidentStateView(BaseModel):
    status: str
    risk_level: RiskLevel | None
    progress: list[str]


class IncidentDetailResponse(BaseModel):
    incident: IncidentView
    summary: IncidentSummary
    state: IncidentStateView
    root_cause: Hypothesis | None
    plan: ActionPlan | None
    approval: ApprovalDecision | None


__all__ = [
    "AlertEvent",
    "IncidentDetailResponse",
    "IncidentStateView",
    "IncidentSummary",
    "IncidentView",
    "IngestRequest",
    "IngestResponse",
    "IngestResult",
    "IngestSummary",
]
