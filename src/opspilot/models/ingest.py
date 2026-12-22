"""Alert-ingest contracts: events, rows and API response schemas (interface 02 §2-3)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from opspilot.models.domain import RiskLevel, Severity

AlertEventStatus = Literal["firing", "resolved"]
AlertRecordStatus = Literal["firing", "resolved", "suppressed"]
AggregationOutcome = Literal["new", "merged", "suppressed", "none"]


class AlertEvent(BaseModel):
    """Inbound alert event (interface 02 §2; design 08 §6.2)."""

    event_id: str
    source: str
    service: str
    metric: str | None = None
    severity: Severity
    status: AlertEventStatus
    labels: dict[str, str] = Field(default_factory=dict)
    value: float | str | None = None
    summary: str | None = Field(default=None, max_length=512)
    starts_at: datetime
    ends_at: datetime | None = None
    external_id: str | None = None
    fingerprint: str | None = None
    raw_ref: str | None = None


class AlertRecord(BaseModel):
    """A row of ``domain.alerts`` (design 06 §6.2)."""

    id: int | None = None
    fingerprint: str
    service: str
    metric: str | None = None
    severity: Severity
    labels: dict[str, str] = Field(default_factory=dict)
    status: AlertRecordStatus = "firing"
    first_seen: datetime
    last_seen: datetime
    count: int = 1
    raw_ref: str | None = None
    created_at: datetime
    incident_id: str | None = None
    suppressed_until: datetime | None = None
    suppressed_by: str | None = None


class IncidentRow(BaseModel):
    """A row of ``domain.incidents`` (design 06 §6.3)."""

    id: str
    title: str | None = None
    status: str = "triage"
    risk_level: RiskLevel | None = None
    severity: Severity | None = None
    root_cause_id: str | None = None
    thread_id: str
    created_at: datetime
    updated_at: datetime


class IngestResult(BaseModel):
    event_id: str
    accepted: bool
    deduped: bool
    alert_id: int | None
    aggregation: AggregationOutcome
    incident_id: str | None


class IngestSummary(BaseModel):
    accepted: int
    deduped: int
    suppressed: int
    invalid: int


class IngestRequest(BaseModel):
    events: list[AlertEvent] = Field(min_length=1, max_length=1000)


class IngestResponse(BaseModel):
    results: list[IngestResult]
    summary: IngestSummary


__all__ = [
    "AggregationOutcome",
    "AlertEvent",
    "AlertEventStatus",
    "AlertRecord",
    "AlertRecordStatus",
    "IncidentRow",
    "IngestRequest",
    "IngestResponse",
    "IngestResult",
    "IngestSummary",
]
