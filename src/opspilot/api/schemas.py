"""Request/response schemas for the minimal API (interface 01 §5.2, 02 §2-3)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from opspilot.models import ActionPlan, ApprovalDecision, Hypothesis, RiskLevel, Severity


class AlertEvent(BaseModel):
    event_id: str
    source: str
    service: str
    metric: str | None = None
    severity: Severity
    status: Literal["firing", "resolved"]
    labels: dict[str, str] = Field(default_factory=dict)
    value: float | str | None = None
    summary: str | None = Field(default=None, max_length=512)
    starts_at: datetime
    ends_at: datetime | None = None
    external_id: str | None = None
    fingerprint: str | None = None
    raw_ref: str | None = None


class IngestRequest(BaseModel):
    events: list[AlertEvent] = Field(min_length=1, max_length=1000)


class IngestResult(BaseModel):
    event_id: str
    accepted: bool
    deduped: bool
    alert_id: int | None
    aggregation: Literal["new", "merged", "suppressed", "none"]
    incident_id: str | None


class IngestSummary(BaseModel):
    accepted: int
    deduped: int
    suppressed: int
    invalid: int


class IngestResponse(BaseModel):
    results: list[IngestResult]
    summary: IngestSummary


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
