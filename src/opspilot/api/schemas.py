"""Request/response schemas for the console REST API (interface 00 §7, 01, 04)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from opspilot.api.auth import RoleName
from opspilot.models import (
    ActionPlan,
    Hypothesis,
    RiskLevel,
    Severity,
)
from opspilot.models.ingest import (
    AlertEvent,
    IngestRequest,
    IngestResponse,
    IngestResult,
    IngestSummary,
)

AlertStatus = Literal["firing", "resolved", "suppressed"]
ApprovalStatusView = Literal[
    "pending", "approved", "edited", "rejected", "escalated", "expired"
]
DecisionKind = Literal["approve", "edit", "reject"]
IncidentAction = Literal["replan", "cancel", "escalate"]
PlaybookRisk = Literal["L0", "L1", "L2"]
PlaybookStatus = Literal["draft", "published"]
ChunkRoleView = Literal["parent", "child"]
MemoryKindView = Literal["episodic", "semantic", "procedural"]
EvalStatus = Literal["running", "passed", "failed"]


class ListPage[T](BaseModel):
    items: list[T]
    next_cursor: str | None
    total: int | None = None


# --- auth ---


class UserView(BaseModel):
    id: str
    name: str
    roles: list[RoleName]


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    token: str
    expires_at: datetime
    user: UserView


class ReauthRequest(BaseModel):
    password: str


class ReauthResponse(BaseModel):
    reauth_token: str
    expires_at: datetime
    scope: Literal["L2"] = "L2"


# --- alerts ---


class AlertView(BaseModel):
    id: int
    fingerprint: str
    service: str
    metric: str | None = None
    severity: Severity
    labels: dict[str, str] = Field(default_factory=dict)
    status: AlertStatus
    first_seen: datetime
    last_seen: datetime
    count: int
    raw_ref: str | None = None


class AlertDedupInfo(BaseModel):
    fingerprint: str
    merged_alerts: int


class SuppressionInfo(BaseModel):
    suppressed_by: str
    until: datetime


class RelatedIncident(BaseModel):
    incident_id: str
    status: str


class AlertDetailResponse(BaseModel):
    alert: AlertView
    dedup: AlertDedupInfo
    suppression: SuppressionInfo | None
    related_incident: RelatedIncident | None
    raw_ref: str | None


class SilenceAlertRequest(BaseModel):
    until: datetime
    reason: str = Field(min_length=1)


class MergeAlertRequest(BaseModel):
    incident_id: str


class MergeAlertResponse(BaseModel):
    alert_id: int
    incident_id: str


# --- incidents ---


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


class IncidentApprovalView(BaseModel):
    """Approval summary on incident detail; also carries the graph decision fields."""

    id: str | None = None
    incident_id: str | None = None
    plan_id: str | None = None
    status: str | None = None
    risk_level: Literal["L1", "L2"] | None = None
    version: int | None = None
    decided_by: str | None = None
    decision: DecisionKind | None = None
    decision_payload: dict[str, object] | None = None
    sla_deadline: datetime | None = None
    next_check_at: datetime | None = None
    created_at: datetime | None = None
    decided_at: datetime | None = None
    action: str | None = None
    by: str | None = None
    ts: datetime | None = None


class IncidentDetailResponse(BaseModel):
    incident: IncidentView
    summary: IncidentSummary
    state: IncidentStateView
    root_cause: Hypothesis | None
    plan: ActionPlan | None
    approval: IncidentApprovalView | None = None


class EvidenceView(BaseModel):
    evidence_id: str
    incident_id: str
    source_type: str
    source_ref: str
    snippet: str
    ts: datetime
    confidence: float
    agent: str
    payload_ref: str | None = None


class HypothesisView(BaseModel):
    id: str
    incident_id: str
    round: int
    statement: str
    confidence: float
    evidence_ids: list[str]
    status: str
    created_at: datetime


class HypothesisListResponse(BaseModel):
    items: list[HypothesisView]
    selected_id: str | None


class PlanView(BaseModel):
    id: str
    incident_id: str
    root_cause_id: str | None
    plan_version: int
    action_id: str
    params: dict[str, str]
    risk_level: RiskLevel
    dry_run_ok: bool
    status: str
    created_at: datetime


class PlanListResponse(BaseModel):
    items: list[PlanView]
    current: str | None


class ActionExecutionView(BaseModel):
    id: str
    plan_id: str
    incident_id: str
    idempotency_key: str
    attempt: int
    action_id: str
    status: str
    result: dict[str, object]
    started_at: datetime | None
    finished_at: datetime | None


class TimelineItem(BaseModel):
    ts: datetime
    type: str
    actor: str
    summary: str


class TimelineResponse(BaseModel):
    items: list[TimelineItem]
    next_cursor: str | None


class UserRolesUpdate(BaseModel):
    roles: list[RoleName]


class UserRolesResponse(BaseModel):
    id: str
    roles: list[RoleName]


class IncidentActionRequest(BaseModel):
    action: IncidentAction
    reason: str | None = None


class IncidentActionResponse(BaseModel):
    incident_id: str
    accepted: bool
    event_id: str


# --- approvals ---


class ApprovalView(BaseModel):
    id: str
    incident_id: str
    plan_id: str
    status: ApprovalStatusView
    risk_level: Literal["L1", "L2"]
    version: int
    decided_by: str | None
    decision: DecisionKind | None
    decision_payload: dict[str, object] | None
    sla_deadline: datetime
    next_check_at: datetime
    created_at: datetime
    decided_at: datetime | None


class ApprovalListItem(ApprovalView):
    incident_title: str | None = None
    action_id: str = ""
    sla_remaining_seconds: int = 0


class DryRunInfo(BaseModel):
    ok: bool
    impact: str


class ApprovalDetailResponse(BaseModel):
    approval: ApprovalView
    incident: IncidentView
    root_cause: Hypothesis | None
    plan: PlanView | None
    evidence: list[EvidenceView]
    dry_run: DryRunInfo
    sla_remaining_seconds: int
    can_decide: bool
    requires_reauth: bool


class DecisionRequest(BaseModel):
    decision: DecisionKind
    reason: str = Field(min_length=1)
    expected_version: int = Field(ge=0)
    edits: dict[str, str] | None = None


class DecisionResponse(BaseModel):
    approval: ApprovalView
    incident_status: str
    resumed: bool


# --- stats / audit / health ---


class StatsWindow(BaseModel):
    from_: datetime = Field(alias="from")
    to: datetime
    interval: str
    model_config = {"populate_by_name": True}


class AlertsBySeverity(BaseModel):
    critical: int
    warning: int
    info: int


class CostInfo(BaseModel):
    tokens_total: int
    usd_total: float


class KpiInfo(BaseModel):
    active_alerts: int
    alerts_by_severity: AlertsBySeverity
    open_incidents: int
    pending_approvals: int
    automation_rate: float
    mttr_seconds: int
    noise_reduction_rate: float
    approval_latency_seconds_p95: int
    cost: CostInfo


class SeriesInfo(BaseModel):
    alerts: list[dict[str, object]] = Field(default_factory=list)
    top_services: list[dict[str, object]] = Field(default_factory=list)
    execution_results: dict[str, int] = Field(default_factory=dict)


class QualityInfo(BaseModel):
    retrieval_recall_at_k: float
    retrieval_mrr: float
    root_cause_hit_rate: float


class StatsResponse(BaseModel):
    window: StatsWindow
    kpi: KpiInfo
    series: SeriesInfo
    quality: QualityInfo | None = None


class AuditEventView(BaseModel):
    id: int | None
    incident_id: str | None
    thread_id: str | None
    actor: str
    action: str
    payload: dict[str, object] | None
    ts: datetime


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class DepsInfo(BaseModel):
    postgres: Literal["ok", "down"]
    redis: Literal["ok", "down"]
    worker: Literal["ok", "down"]


class ReadyResponse(BaseModel):
    status: Literal["ready", "down"]
    deps: DepsInfo


# --- management: playbooks / memory / eval / settings ---


class PlaybookView(BaseModel):
    id: str
    title: str
    service: str | None
    action_id: str
    risk_level: PlaybookRisk
    version: int
    status: PlaybookStatus
    created_at: datetime
    updated_at: datetime


class ChunkStats(BaseModel):
    parents: int
    children: int


class PlaybookDetailResponse(BaseModel):
    playbook: PlaybookView
    content: str
    chunk_stats: ChunkStats
    versions: list[int]


class PlaybookCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    service: str | None = None
    action_id: str = Field(min_length=1, max_length=64)
    risk_level: PlaybookRisk
    content: str = Field(min_length=1)


class PlaybookUpdateRequest(PlaybookCreateRequest):
    pass


class PlaybookMutationResponse(BaseModel):
    id: str
    version: int
    status: PlaybookStatus


class PlaybookPublishRequest(BaseModel):
    version: int | None = None


class PlaybookPublishResponse(BaseModel):
    playbook_id: str
    job_id: str
    version: int


class PlaybookRollbackRequest(BaseModel):
    to_version: int


class ChunkView(BaseModel):
    id: str
    playbook_id: str
    chunk_index: int
    parent_id: str | None
    chunk_role: ChunkRoleView
    content: str
    context_header: str | None
    heading_path: str
    meta: dict[str, object]
    created_at: datetime


class MemoryView(BaseModel):
    id: str
    kind: MemoryKindView
    ref_id: str | None
    content: str
    expires_at: datetime | None
    created_at: datetime


class EvalRunView(BaseModel):
    id: str
    dataset: str
    graph_version: str | None
    status: EvalStatus
    metrics: dict[str, object] | None
    started_at: datetime
    finished_at: datetime | None
    updated_at: datetime | None = None


class EvalRunDetailResponse(EvalRunView):
    metrics: dict[str, float]  # type: ignore[assignment]
    recall_at_k: float
    mrr: float
    ndcg: float
    root_cause_hit_rate: float


class EvalRunCreateRequest(BaseModel):
    dataset: str = Field(min_length=1)
    graph_version: str | None = None


class EvalRunCreateResponse(BaseModel):
    id: str
    status: EvalStatus


class SilenceView(BaseModel):
    id: str
    matchers: dict[str, object]
    starts_at: datetime
    ends_at: datetime
    created_by: str
    reason: str


class SilenceCreateRequest(BaseModel):
    matchers: dict[str, object]
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(min_length=1)


class SilenceCreateResponse(BaseModel):
    id: str


class ChannelsView(BaseModel):
    id: str
    type: str
    target_masked: str
    enabled: bool


IncidentDetailResponse.model_rebuild()


__all__ = [
    "AlertEvent",
    "IngestRequest",
    "IngestResponse",
    "IngestResult",
    "IngestSummary",
]
