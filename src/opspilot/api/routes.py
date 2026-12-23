"""Console REST API, SSE and management routes (interface 00/01/02/04; T11)."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, cast

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from sse_starlette.sse import EventSourceResponse

from opspilot.api.auth import (
    ADMIN_ROLES,
    APPROVER_ROLES,
    AUTH_COOKIE,
    OPS_ROLES,
    READ_ROLES,
    AuthService,
    AuthUser,
    ForbiddenError,
    ReauthRequiredError,
    ensure_capability,
)
from opspilot.api.context import ApiContext
from opspilot.api.errors import ApiError
from opspilot.api.events import event_stream
from opspilot.api.pagination import paginate
from opspilot.api.schemas import (
    ActionExecutionView,
    AlertDetailResponse,
    AlertsBySeverity,
    AlertView,
    ApprovalDetailResponse,
    ApprovalListItem,
    AuditEventView,
    ChannelsView,
    ChunkRoleView,
    ChunkView,
    CostInfo,
    DecisionRequest,
    DecisionResponse,
    DryRunInfo,
    EvalRunCreateRequest,
    EvalRunCreateResponse,
    EvalRunDetailResponse,
    EvalRunView,
    EvidenceView,
    HealthResponse,
    HypothesisListResponse,
    IncidentActionRequest,
    IncidentActionResponse,
    IncidentApprovalView,
    IncidentDetailResponse,
    IncidentStateView,
    IncidentSummary,
    IncidentView,
    IngestRequest,
    IngestResponse,
    KpiInfo,
    ListPage,
    LoginRequest,
    LoginResponse,
    MemoryView,
    MergeAlertRequest,
    MergeAlertResponse,
    PlanListResponse,
    PlaybookCreateRequest,
    PlaybookDetailResponse,
    PlaybookMutationResponse,
    PlaybookPublishRequest,
    PlaybookPublishResponse,
    PlaybookRollbackRequest,
    PlaybookUpdateRequest,
    PlaybookView,
    ReadyResponse,
    ReauthRequest,
    ReauthResponse,
    RelatedIncident,
    SeriesInfo,
    SilenceAlertRequest,
    SilenceCreateRequest,
    SilenceCreateResponse,
    SilenceView,
    StatsResponse,
    StatsWindow,
    SuppressionInfo,
    TimelineItem,
    TimelineResponse,
    UserRolesResponse,
    UserRolesUpdate,
    UserView,
)
from opspilot.api.views import (
    alert_view,
    approval_view,
    evidence_views,
    execution_view,
    hypothesis_views,
    incident_view,
    plan_view,
)
from opspilot.approvals import (
    ApprovalConflictError,
    ApprovalEditError,
    ApprovalNotFoundError,
)
from opspilot.ingest import summarize_ingest_results
from opspilot.memory import MemoryNotFoundError, MemoryPermissionError
from opspilot.models import (
    ActionPlan,
    ApprovalDecision,
    Evidence,
    ExecutionResult,
    Hypothesis,
    RiskLevel,
    Severity,
)
from opspilot.models.ingest import AlertRecord, IncidentRow
from opspilot.observability.failure import classify_failure

TERMINAL_INCIDENT_STATUSES: frozenset[str] = frozenset({"done", "escalated", "failed"})
SEVERITIES: frozenset[str] = frozenset({"critical", "warning", "info"})
RISK_LEVELS: frozenset[str] = frozenset({"L0", "L1", "L2"})
INCIDENT_STATUSES: frozenset[str] = frozenset(
    {
        "triage",
        "investigating",
        "diagnosed",
        "awaiting_approval",
        "executing",
        "verifying",
        "done",
        "escalated",
        "failed",
    }
)
INTERVAL_SECONDS: dict[str, int] = {"1m": 60, "5m": 300, "1h": 3600, "1d": 86400}


def _validate_values(field: str, values: set[str], allowed: set[str] | frozenset[str]) -> None:
    invalid = sorted(values - allowed)
    if invalid:
        raise ApiError(400, "ERR_INVALID", f"invalid {field}: {', '.join(invalid)}")


def _terms(values: Sequence[str] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        result.extend(item.strip() for item in value.split(",") if item.strip())
    return result


def _parse_labels(values: Sequence[str] | None) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for raw in _terms(values):
        if ":" not in raw:
            raise ApiError(400, "ERR_INVALID", f"label must be key:value, got {raw!r}")
        key, value = raw.split(":", 1)
        pairs.append((key, value))
    return pairs


def _coerce_evidence(value: object) -> Evidence:
    return value if isinstance(value, Evidence) else Evidence.model_validate(value)


def _coerce_hypothesis(value: object) -> Hypothesis:
    return value if isinstance(value, Hypothesis) else Hypothesis.model_validate(value)


def _coerce_plan(value: object) -> ActionPlan:
    return value if isinstance(value, ActionPlan) else ActionPlan.model_validate(value)


def _coerce_execution(value: object) -> ExecutionResult:
    return (
        value
        if isinstance(value, ExecutionResult)
        else ExecutionResult.model_validate(value)
    )


def _ctx_from_request(request: Request) -> ApiContext:
    context: object = getattr(request.app.state, "api_ctx", None)
    if not isinstance(context, ApiContext):
        raise RuntimeError("API context is not initialized")
    return context


async def require_user(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> AuthUser:
    user = _authenticate(
        _ctx_from_request(request).auth,
        authorization,
        request.cookies.get(AUTH_COOKIE),
        required=True,
    )
    assert user is not None
    return user


async def optional_user(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> AuthUser | None:
    return _authenticate(
        _ctx_from_request(request).auth,
        authorization,
        request.cookies.get(AUTH_COOKIE),
        required=False,
    )


def register_routes(app: FastAPI, ctx: ApiContext) -> None:
    # --- auth ---

    @app.post("/api/v1/auth/login", response_model=LoginResponse)
    async def login(body: LoginRequest) -> LoginResponse:
        token, expires_at, user = ctx.auth.login(body.username, body.password)
        return LoginResponse(
            token=token,
            expires_at=expires_at,
            user=UserView(id=user.id, name=user.name, roles=list(user.roles)),
        )

    @app.post("/api/v1/auth/reauth", response_model=ReauthResponse)
    async def reauth(
        body: ReauthRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> ReauthResponse:
        ensure_capability(user, APPROVER_ROLES)
        token, expires_at = ctx.auth.reauth(user, body.password)
        return ReauthResponse(reauth_token=token, expires_at=expires_at, scope="L2")

    @app.get("/api/v1/me", response_model=UserView)
    async def me(user: Annotated[AuthUser, Depends(require_user)]) -> UserView:
        return UserView(id=user.id, name=user.name, roles=list(user.roles))

    # --- alerts ---

    @app.get("/api/v1/alerts", response_model=ListPage[AlertView])
    async def list_alerts(
        user: Annotated[AuthUser, Depends(require_user)],
        view: Literal["dedup", "raw"] = "dedup",
        service: Annotated[list[str] | None, Query()] = None,
        severity: Annotated[list[str] | None, Query()] = None,
        status: Annotated[list[str] | None, Query()] = None,
        label: Annotated[list[str] | None, Query()] = None,
        q: str | None = None,
        from_: Annotated[datetime | None, Query(alias="from")] = None,
        to: datetime | None = None,
        limit: int = 50,
        cursor: str | None = None,
        order: Literal["asc", "desc"] = "desc",
    ) -> ListPage[AlertView]:
        ensure_capability(user, READ_ROLES)
        records = list(await ctx.ingest_store.list_alerts())
        services = set(_terms(service))
        severities = set(_terms(severity))
        statuses = set(_terms(status))
        _validate_values("severity", severities, SEVERITIES)
        _validate_values("status", statuses, {"firing", "resolved", "suppressed"})
        labels = _parse_labels(label)
        needle = q.lower() if q else None
        filtered: list[AlertRecord] = []
        for record in records:
            if services and record.service not in services:
                continue
            if severities and record.severity not in severities:
                continue
            if statuses and record.status not in statuses:
                continue
            if from_ is not None and record.last_seen < _aware(from_):
                continue
            if to is not None and record.last_seen > _aware(to):
                continue
            if any(record.labels.get(key) != value for key, value in labels):
                continue
            if needle is not None:
                haystack = " ".join(
                    [
                        record.fingerprint,
                        record.service,
                        record.metric or "",
                        " ".join(f"{k}={v}" for k, v in record.labels.items()),
                    ]
                ).lower()
                if needle not in haystack:
                    continue
            filtered.append(record)
        filtered.sort(
            key=lambda item: (item.last_seen, item.id or 0), reverse=order == "desc"
        )
        page, next_cursor = paginate(filtered, limit=limit, cursor=cursor)
        return ListPage[AlertView](
            items=[alert_view(item) for item in page],
            next_cursor=next_cursor,
            total=len(filtered),
        )

    @app.get("/api/v1/alerts/{id}", response_model=AlertDetailResponse)
    async def get_alert(
        id: int,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> AlertDetailResponse:
        ensure_capability(user, READ_ROLES)
        record = await ctx.ingest_store.get_alert_by_id(id)
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"alert {id} not found")
        suppression: SuppressionInfo | None = None
        if record.status == "suppressed":
            suppression = SuppressionInfo(
                suppressed_by=record.suppressed_by or "ingest-rule",
                until=record.suppressed_until or record.last_seen,
            )
        related: RelatedIncident | None = None
        if record.incident_id is not None:
            incident = await ctx.ingest_store.get_incident(record.incident_id)
            related = RelatedIncident(
                incident_id=record.incident_id,
                status=incident.status if incident is not None else "unknown",
            )
        return AlertDetailResponse(
            alert=alert_view(record),
            dedup={"fingerprint": record.fingerprint, "merged_alerts": record.count},
            suppression=suppression,
            related_incident=related,
            raw_ref=record.raw_ref,
        )

    @app.post("/api/v1/alerts/{id}/silence", status_code=204)
    async def silence_alert(
        id: int,
        body: SilenceAlertRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> Response:
        ensure_capability(user, OPS_ROLES)
        updated = await ctx.ingest_store.suppress_alert(
            id, until=body.until, reason=body.reason
        )
        if updated is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"alert {id} not found")
        await ctx.auditor.log(
            action="alert.silenced",
            actor=user.name,
            incident_id=updated.incident_id,
            thread_id=updated.incident_id,
            payload={
                "alert_id": id,
                "until": body.until.isoformat(),
                "reason": body.reason,
            },
            ts=ctx.clock(),
        )
        return Response(status_code=204)

    @app.post("/api/v1/alerts/{id}/merge", response_model=MergeAlertResponse)
    async def merge_alert(
        id: int,
        body: MergeAlertRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> MergeAlertResponse:
        ensure_capability(user, OPS_ROLES)
        alert = await ctx.ingest_store.get_alert_by_id(id)
        if alert is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"alert {id} not found")
        if not _is_uuid(body.incident_id):
            raise ApiError(404, "ERR_NOT_FOUND", f"incident {body.incident_id} not found")
        incident = await ctx.ingest_store.get_incident(body.incident_id)
        if incident is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"incident {body.incident_id} not found")
        if incident.status in TERMINAL_INCIDENT_STATUSES:
            raise ApiError(409, "ERR_CONFLICT", "incident is in a terminal status")
        await ctx.ingest_store.assign_incident_by_alert_id(id, body.incident_id)
        await ctx.auditor.log(
            action="alert.merged",
            actor=user.name,
            incident_id=body.incident_id,
            thread_id=body.incident_id,
            payload={"alert_id": id, "incident_id": body.incident_id},
            ts=ctx.clock(),
        )
        return MergeAlertResponse(alert_id=id, incident_id=body.incident_id)

    # --- incidents ---

    @app.get("/api/v1/incidents", response_model=ListPage[IncidentView])
    async def list_incidents(
        user: Annotated[AuthUser, Depends(require_user)],
        status: Annotated[list[str] | None, Query()] = None,
        risk_level: Annotated[list[str] | None, Query()] = None,
        severity: Annotated[list[str] | None, Query()] = None,
        service: Annotated[list[str] | None, Query()] = None,
        from_: Annotated[datetime | None, Query(alias="from")] = None,
        to: datetime | None = None,
        updated_since: datetime | None = None,
        q: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        order: Literal["asc", "desc"] = "desc",
    ) -> ListPage[IncidentView]:
        ensure_capability(user, READ_ROLES)
        rows = list(await ctx.ingest_store.list_incidents())
        statuses = set(_terms(status))
        risks = set(_terms(risk_level))
        severities = set(_terms(severity))
        _validate_values("status", statuses, INCIDENT_STATUSES)
        _validate_values("risk_level", risks, RISK_LEVELS)
        _validate_values("severity", severities, SEVERITIES)
        services = set(_terms(service))
        service_by_incident: dict[str, set[str]] = {}
        if services:
            for alert in await ctx.ingest_store.list_alerts():
                if alert.incident_id is not None:
                    service_by_incident.setdefault(alert.incident_id, set()).add(
                        alert.service
                    )
        needle = q.lower() if q else None
        filtered: list[IncidentRow] = []
        for row in rows:
            if statuses and row.status not in statuses:
                continue
            if risks and (row.risk_level or "") not in risks:
                continue
            if severities and (row.severity or "") not in severities:
                continue
            if services and not (service_by_incident.get(row.id, set()) & services):
                continue
            if from_ is not None and row.updated_at < _aware(from_):
                continue
            if to is not None and row.updated_at > _aware(to):
                continue
            if updated_since is not None and row.updated_at < _aware(updated_since):
                continue
            if needle is not None and needle not in (row.title or "").lower():
                continue
            filtered.append(row)
        filtered.sort(
            key=lambda row: (row.updated_at, row.id), reverse=order == "desc"
        )
        page, next_cursor = paginate(filtered, limit=limit, cursor=cursor)
        return ListPage[IncidentView](
            items=[incident_view(row) for row in page],
            next_cursor=next_cursor,
            total=len(filtered),
        )

    @app.get("/api/v1/incidents/{id}", response_model=IncidentDetailResponse)
    async def get_incident(
        id: str,
        user: Annotated[AuthUser | None, Depends(optional_user)],
    ) -> IncidentDetailResponse:
        if user is not None:
            ensure_capability(user, READ_ROLES)
        row = await _require_incident(ctx, id)
        values = await _state_values(ctx, id)
        runtime = ctx.incidents.get(id)
        status = (
            runtime.override_status
            if runtime is not None and runtime.override_status is not None
            else str(values.get("status", row.status))
        )
        risk = values.get("risk_level", row.risk_level)
        root_cause = _optional_hypothesis(values.get("root_cause"))
        plan = _optional_plan(values.get("plan"))
        evidence = [
            _coerce_evidence(item)
            for item in values.get("evidence", [])
            if item is not None
        ]
        incident = IncidentView(
            incident_id=row.id,
            title=row.title or f"incident {row.id}",
            status=status,
            risk_level=cast(RiskLevel | None, risk if risk in RISK_LEVELS else None),
            severity=row.severity,
            root_cause_id=root_cause.id if root_cause is not None else row.root_cause_id,
            thread_id=row.thread_id,
            created_at=row.created_at,
            updated_at=runtime.updated_at if runtime is not None else row.updated_at,
        )
        summary = IncidentSummary(
            rounds=int(values.get("investigation_rounds", 0) or 0),
            evidence_count=len(evidence),
            token_spent=int(values.get("token_spent", 0) or 0),
            confidence=float(values.get("confidence", 0.0) or 0.0),
        )
        state_view = IncidentStateView(
            status=status,
            risk_level=cast(RiskLevel | None, risk if risk in RISK_LEVELS else None),
            progress=list(runtime.progress) if runtime is not None else [status],
        )
        approvals = [
            item
            for item in await ctx.approval_store.list_all()
            if item.incident_id == id
        ]
        approvals.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        approval_row = approvals[0] if approvals else None
        graph_decision = values.get("approval")
        decision = (
            graph_decision
            if isinstance(graph_decision, ApprovalDecision)
            else (
                ApprovalDecision.model_validate(graph_decision)
                if graph_decision is not None
                else None
            )
        )
        approval_view_payload: IncidentApprovalView | None = None
        if approval_row is not None:
            base = approval_view(approval_row).model_dump()
            approval_view_payload = IncidentApprovalView(**base)
        if decision is not None:
            if approval_view_payload is None:
                approval_view_payload = IncidentApprovalView()
            approval_view_payload.action = decision.action
            approval_view_payload.by = decision.by
            approval_view_payload.ts = decision.ts
        return IncidentDetailResponse(
            incident=incident,
            summary=summary,
            state=state_view,
            root_cause=root_cause,
            plan=plan,
            approval=approval_view_payload,
        )

    @app.get(
        "/api/v1/incidents/{id}/evidence",
        response_model=ListPage[EvidenceView],
    )
    async def incident_evidence(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
        source_type: Annotated[list[str] | None, Query()] = None,
        agent: Annotated[list[str] | None, Query()] = None,
        limit: int = 50,
        cursor: str | None = None,
        order: Literal["asc", "desc"] = "asc",
    ) -> ListPage[EvidenceView]:
        ensure_capability(user, READ_ROLES)
        await _require_incident(ctx, id)
        values = await _state_values(ctx, id)
        evidence = [
            _coerce_evidence(item)
            for item in values.get("evidence", [])
            if item is not None
        ]
        source_types = set(_terms(source_type))
        agents = set(_terms(agent))
        evidence = [
            item
            for item in evidence
            if (not source_types or item.source_type in source_types)
            and (not agents or item.agent in agents)
        ]
        evidence.sort(key=lambda item: (item.ts, item.evidence_id), reverse=order == "desc")
        views = evidence_views(id, evidence)
        page, next_cursor = paginate(views, limit=limit, cursor=cursor)
        return ListPage[EvidenceView](
            items=page, next_cursor=next_cursor, total=len(views)
        )

    @app.get(
        "/api/v1/incidents/{id}/hypotheses",
        response_model=HypothesisListResponse,
    )
    async def incident_hypotheses(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> HypothesisListResponse:
        ensure_capability(user, READ_ROLES)
        row = await _require_incident(ctx, id)
        values = await _state_values(ctx, id)
        hypotheses = [
            _coerce_hypothesis(item)
            for item in values.get("hypotheses", [])
            if item is not None
        ]
        root = _optional_hypothesis(values.get("root_cause"))
        if root is not None and all(item.id != root.id for item in hypotheses):
            hypotheses.append(root)
        hypotheses.sort(key=lambda item: (-item.confidence, item.id))
        views = hypothesis_views(
            id, hypotheses, created_at=row.updated_at
        )
        return HypothesisListResponse(
            items=views, selected_id=root.id if root is not None else None
        )

    @app.get(
        "/api/v1/incidents/{id}/plans", response_model=PlanListResponse
    )
    async def incident_plans(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> PlanListResponse:
        ensure_capability(user, READ_ROLES)
        row = await _require_incident(ctx, id)
        values = await _state_values(ctx, id)
        plan = _optional_plan(values.get("plan"))
        if plan is None:
            return PlanListResponse(items=[], current=None)
        root = _optional_hypothesis(values.get("root_cause"))
        view = plan_view(
            id,
            plan,
            root_cause_id=root.id if root is not None else row.root_cause_id,
            created_at=row.updated_at,
        )
        return PlanListResponse(items=[view], current=view.id)

    @app.get(
        "/api/v1/incidents/{id}/executions",
        response_model=ListPage[ActionExecutionView],
    )
    async def incident_executions(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
        limit: int = 50,
        cursor: str | None = None,
        order: Literal["asc", "desc"] = "asc",
    ) -> ListPage[ActionExecutionView]:
        ensure_capability(user, READ_ROLES)
        await _require_incident(ctx, id)
        views: list[ActionExecutionView] = []
        records = await ctx.execution_store.list_all(id)
        views.extend(execution_view(record) for record in records)
        values = await _state_values(ctx, id)
        execution = values.get("execution")
        if execution is not None:
            state_view = _execution_from_state(id, values)
            if state_view is not None and all(
                item.id != state_view.id for item in views
            ):
                views.append(state_view)
        views.sort(
            key=lambda item: (
                item.started_at or datetime.min.replace(tzinfo=UTC),
                item.id,
            ),
            reverse=order == "desc",
        )
        page, next_cursor = paginate(views, limit=limit, cursor=cursor)
        return ListPage[ActionExecutionView](
            items=page, next_cursor=next_cursor, total=len(views)
        )

    @app.get(
        "/api/v1/incidents/{id}/timeline",
        response_model=TimelineResponse,
    )
    async def incident_timeline(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
        limit: int = 50,
        cursor: str | None = None,
    ) -> TimelineResponse:
        ensure_capability(user, READ_ROLES)
        await _require_incident(ctx, id)
        events = await ctx.auditor.query(
            incident_id=id, limit=1000, order="asc"
        )
        items = [
            TimelineItem(
                ts=event.ts,
                type=event.action,
                actor=event.actor,
                summary=_timeline_summary(event.action, event.payload),
            )
            for event in events
        ]
        page, next_cursor = paginate(items, limit=limit, cursor=cursor)
        return TimelineResponse(items=page, next_cursor=next_cursor)

    @app.post(
        "/api/v1/incidents/{id}/actions",
        response_model=IncidentActionResponse,
    )
    async def incident_action(
        id: str,
        body: IncidentActionRequest,
        user: Annotated[AuthUser, Depends(require_user)],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> JSONResponse:
        ensure_capability(user, OPS_ROLES)
        cached = await ctx.idempotency.get("incident-actions", idempotency_key)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        row = await _require_incident(ctx, id)
        if row.status in TERMINAL_INCIDENT_STATUSES:
            raise ApiError(409, "ERR_CONFLICT", "incident is in a terminal status")
        event_id = f"evt-{uuid.uuid4().hex[:8]}"
        status_code = 202
        if body.action == "cancel":
            await ctx.sync_incident_status(id, "done")
            await _expire_pending_approvals(ctx, id, actor=user.name)
            status_code = 200
        elif body.action == "escalate":
            await ctx.sync_incident_status(id, "escalated")
            await _expire_pending_approvals(ctx, id, actor=user.name)
            status_code = 200
        await ctx.auditor.log(
            action=f"incident.{body.action}",
            actor=user.name,
            incident_id=id,
            thread_id=row.thread_id,
            payload={"reason": body.reason} if body.reason else {},
            ts=ctx.clock(),
        )
        body_dict = IncidentActionResponse(
            incident_id=id, accepted=True, event_id=event_id
        ).model_dump(mode="json")
        await ctx.idempotency.put(
            "incident-actions",
            idempotency_key,
            status_code=status_code,
            body=body_dict,
        )
        return JSONResponse(status_code=status_code, content=body_dict)

    # --- approvals ---

    @app.get("/api/v1/approvals", response_model=ListPage[ApprovalListItem])
    async def list_approvals(
        user: Annotated[AuthUser, Depends(require_user)],
        status: Annotated[list[str] | None, Query()] = None,
        risk_level: Annotated[list[str] | None, Query()] = None,
        incident_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        order: Literal["asc", "desc"] = "asc",
    ) -> ListPage[ApprovalListItem]:
        ensure_capability(user, READ_ROLES)
        statuses = set(_terms(status)) or {"pending"}
        risks = set(_terms(risk_level))
        _validate_values(
            "status",
            statuses,
            {"pending", "approved", "edited", "rejected", "escalated", "expired"},
        )
        _validate_values("risk_level", risks, {"L1", "L2"})
        if incident_id is not None and not _is_uuid(incident_id):
            raise ApiError(400, "ERR_INVALID", "incident_id must be a UUID")
        records = list(await ctx.approval_store.list_all())
        records = [
            record
            for record in records
            if record.status in statuses
            and (not risks or record.risk_level in risks)
            and (incident_id is None or record.incident_id == incident_id)
        ]
        records.sort(
            key=lambda record: (record.sla_deadline, record.id),
            reverse=order == "desc",
        )
        page, next_cursor = paginate(records, limit=limit, cursor=cursor)
        now = ctx.clock()
        items: list[ApprovalListItem] = []
        for record in page:
            row = await ctx.ingest_store.get_incident(record.incident_id)
            values = await _state_values(ctx, record.incident_id)
            plan = _optional_plan(values.get("plan"))
            base = approval_view(record).model_dump()
            items.append(
                ApprovalListItem(
                    **base,
                    incident_title=row.title if row is not None else None,
                    action_id=plan.action_id if plan is not None else "",
                    sla_remaining_seconds=max(
                        0, int((record.sla_deadline - now).total_seconds())
                    ),
                )
            )
        return ListPage[ApprovalListItem](
            items=items, next_cursor=next_cursor, total=len(records)
        )

    @app.get("/api/v1/approvals/{id}", response_model=ApprovalDetailResponse)
    async def get_approval(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> ApprovalDetailResponse:
        ensure_capability(user, READ_ROLES)
        record = (
            await ctx.approval_store.get(id)
            if _is_uuid(id)
            else None
        )
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"approval {id} not found")
        values = await _state_values(ctx, record.incident_id)
        incident_row = await ctx.ingest_store.get_incident(record.incident_id)
        incident = await _incident_for_approval(
            ctx, record, incident_row, values
        )
        root = _optional_hypothesis(values.get("root_cause"))
        plan = _optional_plan(values.get("plan"))
        plan_view_value = (
            plan_view(
                record.incident_id,
                plan,
                root_cause_id=root.id if root is not None else incident.root_cause_id,
                created_at=incident.created_at,
            )
            if plan is not None
            else None
        )
        evidence = [
            _coerce_evidence(item)
            for item in values.get("evidence", [])
            if item is not None
        ]
        now = ctx.clock()
        dry = DryRunInfo(
            ok=bool(plan.dry_run_ok) if plan is not None else False,
            impact=(
                f"{plan.action_id} on {plan.params.get('service', '')}".strip()
                if plan is not None
                else ""
            ),
        )
        return ApprovalDetailResponse(
            approval=approval_view(record),
            incident=incident,
            root_cause=root,
            plan=plan_view_value,
            evidence=evidence_views(record.incident_id, evidence),
            dry_run=dry,
            sla_remaining_seconds=max(
                0, int((record.sla_deadline - now).total_seconds())
            ),
            can_decide=user.has_any(APPROVER_ROLES) and record.status == "pending",
            requires_reauth=record.risk_level == "L2",
        )

    @app.post("/api/v1/approvals/{id}/decision", response_model=DecisionResponse)
    async def decide_approval(
        id: str,
        body: DecisionRequest,
        user: Annotated[AuthUser, Depends(require_user)],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
        reauth_token: Annotated[str | None, Header(alias="X-Reauth-Token")] = None,
    ) -> JSONResponse:
        ensure_capability(user, APPROVER_ROLES)
        record = (
            await ctx.approval_store.get(id)
            if _is_uuid(id)
            else None
        )
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"approval {id} not found")
        if record.risk_level == "L2" and not ctx.auth.verify_reauth(reauth_token, user):
            raise ReauthRequiredError()
        cached = await ctx.idempotency.get(f"approval-decision:{id}", idempotency_key)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        decision = ApprovalDecision.model_validate(
            {
                "action": body.decision,
                "by": user.name,
                "ts": ctx.clock(),
                "edits": body.edits,
            }
        )
        try:
            outcome = await ctx.require_approval_service().decide(
                id,
                expected_version=body.expected_version,
                decision=decision,
                reason=body.reason,
            )
        except ApprovalNotFoundError as exc:
            raise ApiError(404, "ERR_NOT_FOUND", str(exc)) from exc
        except ApprovalConflictError as exc:
            raise ApiError(409, "ERR_CONFLICT", str(exc)) from exc
        except ApprovalEditError as exc:
            raise ApiError(422, "ERR_EDIT", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "ERR_INVALID", str(exc)) from exc
        await ctx.sync_incident_status(record.incident_id, outcome.incident_status)
        values = await _state_values(ctx, record.incident_id)
        await ctx.publish_execution_if_present(record.incident_id, values)
        response = DecisionResponse(
            approval=approval_view(outcome.approval),
            incident_status=outcome.incident_status,
            resumed=True,
        )
        body_dict = response.model_dump(mode="json")
        status_code = 202 if outcome.next_approval is not None else 200
        await ctx.idempotency.put(
            f"approval-decision:{id}",
            idempotency_key,
            status_code=status_code,
            body=body_dict,
        )
        return JSONResponse(status_code=status_code, content=body_dict)

    # --- stats ---

    @app.get("/api/v1/stats", response_model=StatsResponse)
    async def stats(
        user: Annotated[AuthUser, Depends(require_user)],
        from_: Annotated[datetime | None, Query(alias="from")] = None,
        to: datetime | None = None,
        service: Annotated[list[str] | None, Query()] = None,
        interval: Literal["1m", "5m", "1h", "1d"] = "1h",
    ) -> StatsResponse:
        ensure_capability(user, READ_ROLES)
        return await _compute_stats(ctx, from_, to, _terms(service), interval)

    @app.get("/api/v1/stats/export")
    async def stats_export(
        user: Annotated[AuthUser, Depends(require_user)],
        from_: Annotated[datetime | None, Query(alias="from")] = None,
        to: datetime | None = None,
        service: Annotated[list[str] | None, Query()] = None,
        format: Literal["csv", "json"] = "csv",
    ) -> Response:
        ensure_capability(user, READ_ROLES)
        payload = await _compute_stats(ctx, from_, to, _terms(service), "1h")
        if format == "json":
            return JSONResponse(content=payload.model_dump(mode="json", by_alias=True))
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "bucket",
                "alerts",
                "active_alerts",
                "open_incidents",
                "pending_approvals",
                "automation_rate",
                "mttr_seconds",
                "noise_reduction_rate",
                "approval_latency_seconds_p95",
                "tokens_total",
                "usd_total",
            ]
        )
        bucket_rows = payload.series.alerts or [
            {"ts": payload.window.from_.isoformat(), "count": 0}
        ]
        for bucket in bucket_rows:
            writer.writerow(
                [
                    bucket.get("ts", ""),
                    bucket.get("count", 0),
                    payload.kpi.active_alerts,
                    payload.kpi.open_incidents,
                    payload.kpi.pending_approvals,
                    payload.kpi.automation_rate,
                    payload.kpi.mttr_seconds,
                    payload.kpi.noise_reduction_rate,
                    payload.kpi.approval_latency_seconds_p95,
                    payload.kpi.cost.tokens_total,
                    payload.kpi.cost.usd_total,
                ]
            )
        filename = (
            f"stats-{payload.window.from_.isoformat()}-{payload.window.to.isoformat()}.csv"
        )
        return Response(
            content=buffer.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # --- audit ---

    @app.get("/api/v1/audit", response_model=ListPage[AuditEventView])
    async def list_audit(
        user: Annotated[AuthUser, Depends(require_user)],
        incident_id: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        from_: Annotated[datetime | None, Query(alias="from")] = None,
        to: datetime | None = None,
        limit: int = 50,
        cursor: str | None = None,
        order: Literal["asc", "desc"] = "desc",
    ) -> ListPage[AuditEventView]:
        ensure_capability(user, READ_ROLES)
        if incident_id is not None and not _is_uuid(incident_id):
            raise ApiError(400, "ERR_INVALID", "incident_id must be a UUID")
        events = await ctx.auditor.query(
            incident_id=incident_id,
            actor=actor,
            action=action,
            start=_aware(from_) if from_ is not None else None,
            end=_aware(to) if to is not None else None,
            limit=1000,
            order=order,
        )
        views = [
            AuditEventView(
                id=event.id,
                incident_id=event.incident_id,
                thread_id=event.thread_id,
                actor=event.actor,
                action=event.action,
                payload=event.payload,
                ts=event.ts,
            )
            for event in events
        ]
        page, next_cursor = paginate(views, limit=limit, cursor=cursor)
        return ListPage[AuditEventView](items=page, next_cursor=next_cursor)

    # --- health / ready / SSE ---

    @app.get("/api/v1/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/api/v1/ready", response_model=ReadyResponse)
    async def ready() -> JSONResponse:
        deps = await ctx.ready_deps()
        is_ready = (
            deps.postgres == "ok" and deps.redis == "ok" and deps.worker == "ok"
        )
        body = ReadyResponse(
            status="ready" if is_ready else "down", deps=deps
        ).model_dump()
        return JSONResponse(status_code=200 if is_ready else 503, content=body)

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(
            ctx.tracer.metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/api/v1/traces/{trace_id}")
    async def get_trace(
        trace_id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> dict[str, object]:
        ensure_capability(user, READ_ROLES)
        spans = ctx.tracer.trace(trace_id)
        if not spans:
            raise ApiError(404, "ERR_NOT_FOUND", f"trace {trace_id} not found")
        return {
            "trace_id": trace_id,
            "spans": [span.to_dict() for span in spans],
            "failure_layer": classify_failure(spans),
        }

    @app.get("/api/v1/events")
    async def stream_events(
        request: Request,
        user: Annotated[AuthUser | None, Depends(optional_user)],
        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
        since: str | None = None,
        scope: str | None = None,
    ) -> EventSourceResponse:
        if user is not None:
            ensure_capability(user, READ_ROLES)
        after = last_event_id if last_event_id is not None else since
        scopes = (
            {item.strip() for item in scope.split(",") if item.strip()}
            if scope is not None
            else None
        )
        return EventSourceResponse(event_stream(ctx.broker, request, after, scopes))

    # --- ingest (service credential / legacy anonymous-compatible in dev) ---

    @app.post("/api/v1/ingest/alerts", status_code=202, response_model=IngestResponse)
    async def ingest_alerts(
        body: IngestRequest,
        user: Annotated[AuthUser | None, Depends(optional_user)],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> JSONResponse:
        if ctx.settings.ingest_api_key and x_api_key != ctx.settings.ingest_api_key:
            raise ApiError(401, "ERR_AUTH", "invalid ingest API key")
        if user is not None:
            ensure_capability(user, READ_ROLES)
        cached = await ctx.idempotency.get("ingest-alerts", idempotency_key)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        results = [await ctx.record_alert(alert) for alert in body.events]
        for alert, result in zip(body.events, results, strict=True):
            if result.aggregation == "new" and result.incident_id is not None:
                await ctx.investigate_new_incident(alert, result.incident_id)
        response = IngestResponse(
            results=results,
            summary=summarize_ingest_results(results),
        )
        body_dict = response.model_dump(mode="json")
        await ctx.idempotency.put(
            "ingest-alerts",
            idempotency_key,
            status_code=202,
            body=body_dict,
        )
        return JSONResponse(status_code=202, content=body_dict)

    # --- playbooks ---

    @app.get("/api/v1/playbooks", response_model=ListPage[PlaybookView])
    async def list_playbooks(
        user: Annotated[AuthUser, Depends(require_user)],
        service: str | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        order: Literal["asc", "desc"] = "desc",
    ) -> ListPage[PlaybookView]:
        ensure_capability(user, READ_ROLES)
        if status is not None and status not in {"draft", "published"}:
            raise ApiError(400, "ERR_INVALID", "invalid playbook status")
        records = ctx.management.list_playbooks()
        needle = q.lower() if q else None
        records = [
            record
            for record in records
            if (service is None or record.service == service)
            and (status is None or record.status == status)
            and (
                needle is None
                or needle in record.title.lower()
                or needle in record.action_id.lower()
            )
        ]
        if order == "asc":
            records.reverse()
        page, next_cursor = paginate(records, limit=limit, cursor=cursor)
        return ListPage[PlaybookView](
            items=[ctx.management.playbook_view(record) for record in page],
            next_cursor=next_cursor,
            total=len(records),
        )

    @app.get("/api/v1/playbooks/{id}", response_model=PlaybookDetailResponse)
    async def get_playbook(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> PlaybookDetailResponse:
        ensure_capability(user, READ_ROLES)
        record = ctx.management.get_playbook(id)
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"playbook {id} not found")
        parents, children = ctx.management.chunk_stats(record)
        return PlaybookDetailResponse(
            playbook=ctx.management.playbook_view(record),
            content=record.content,
            chunk_stats={"parents": parents, "children": children},
            versions=sorted(record.snapshots),
        )

    @app.post(
        "/api/v1/playbooks", status_code=201, response_model=PlaybookMutationResponse
    )
    async def create_playbook(
        body: PlaybookCreateRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> PlaybookMutationResponse:
        ensure_capability(user, ADMIN_ROLES)
        record = ctx.management.create_playbook(body)
        return PlaybookMutationResponse(
            id=record.id, version=record.version, status=record.status
        )

    @app.put("/api/v1/playbooks/{id}", response_model=PlaybookMutationResponse)
    async def update_playbook(
        id: str,
        body: PlaybookUpdateRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> PlaybookMutationResponse:
        ensure_capability(user, ADMIN_ROLES)
        record = ctx.management.update_playbook(id, body)
        return PlaybookMutationResponse(
            id=record.id, version=record.version, status=record.status
        )

    @app.post(
        "/api/v1/playbooks/{id}/publish",
        status_code=202,
        response_model=PlaybookPublishResponse,
    )
    async def publish_playbook(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
        body: PlaybookPublishRequest | None = None,
    ) -> PlaybookPublishResponse:
        ensure_capability(user, ADMIN_ROLES)
        record, job_id = ctx.management.publish_playbook(
            id, body.version if body is not None else None
        )
        return PlaybookPublishResponse(
            playbook_id=record.id, job_id=job_id, version=record.version
        )

    @app.post(
        "/api/v1/playbooks/{id}/rollback",
        status_code=202,
        response_model=PlaybookPublishResponse,
    )
    async def rollback_playbook(
        id: str,
        body: PlaybookRollbackRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> PlaybookPublishResponse:
        ensure_capability(user, ADMIN_ROLES)
        record, job_id = ctx.management.rollback_playbook(id, body.to_version)
        return PlaybookPublishResponse(
            playbook_id=record.id, job_id=job_id, version=record.version
        )

    @app.get(
        "/api/v1/playbooks/{id}/chunks",
        response_model=ListPage[ChunkView],
    )
    async def playbook_chunks(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
        role: ChunkRoleView | None = None,
        q: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> ListPage[ChunkView]:
        ensure_capability(user, READ_ROLES)
        chunks = ctx.management.list_chunks(id)
        needle = q.lower() if q else None
        chunks = [
            chunk
            for chunk in chunks
            if (role is None or chunk.chunk_role == role)
            and (needle is None or needle in chunk.content.lower())
        ]
        page, next_cursor = paginate(chunks, limit=limit, cursor=cursor)
        return ListPage[ChunkView](
            items=page, next_cursor=next_cursor, total=len(chunks)
        )

    # --- memory ---

    @app.get("/api/v1/memory", response_model=ListPage[MemoryView])
    async def list_memory(
        user: Annotated[AuthUser, Depends(require_user)],
        kind: Literal["episodic", "semantic", "procedural"] | None = None,
        ref_id: str | None = None,
        q: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> ListPage[MemoryView]:
        ensure_capability(user, READ_ROLES)
        records = await ctx.memory.retrieve(
            q or "", kind=kind, ref_id=ref_id, limit=1000
        )
        views = [
            MemoryView(
                id=record.id,
                kind=record.kind,
                ref_id=record.ref_id,
                content=record.content,
                expires_at=record.expires_at,
                created_at=record.created_at,
            )
            for record in records
        ]
        page, next_cursor = paginate(views, limit=limit, cursor=cursor)
        return ListPage[MemoryView](
            items=page, next_cursor=next_cursor, total=len(views)
        )

    @app.delete("/api/v1/memory/{id}", status_code=204)
    async def delete_memory(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> Response:
        ensure_capability(user, ADMIN_ROLES)
        if not _is_uuid(id):
            raise ApiError(404, "ERR_NOT_FOUND", f"memory {id} not found")
        try:
            await ctx.memory.delete(id, actor=user.name, role="admin")
        except MemoryNotFoundError as exc:
            raise ApiError(404, "ERR_NOT_FOUND", str(exc)) from exc
        except MemoryPermissionError as exc:
            raise ForbiddenError(str(exc)) from exc
        return Response(status_code=204)

    # --- eval runs ---

    @app.get("/api/v1/eval-runs", response_model=ListPage[EvalRunView])
    async def list_eval_runs(
        user: Annotated[AuthUser, Depends(require_user)],
        dataset: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> ListPage[EvalRunView]:
        ensure_capability(user, READ_ROLES)
        if status is not None and status not in {"running", "passed", "failed"}:
            raise ApiError(400, "ERR_INVALID", "invalid eval status")
        records = ctx.management.list_eval_runs()
        records = [
            record
            for record in records
            if (dataset is None or record.dataset == dataset)
            and (status is None or record.status == status)
        ]
        page, next_cursor = paginate(records, limit=limit, cursor=cursor)
        return ListPage[EvalRunView](
            items=[ctx.management.eval_run_view(record) for record in page],
            next_cursor=next_cursor,
            total=len(records),
        )

    @app.get("/api/v1/eval-runs/{id}", response_model=EvalRunDetailResponse)
    async def get_eval_run(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> EvalRunDetailResponse:
        ensure_capability(user, READ_ROLES)
        record = ctx.management.get_eval_run(id)
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"eval run {id} not found")
        return ctx.management.eval_run_detail(record)

    @app.post(
        "/api/v1/eval-runs", status_code=202, response_model=EvalRunCreateResponse
    )
    async def create_eval_run(
        body: EvalRunCreateRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> EvalRunCreateResponse:
        ensure_capability(user, ADMIN_ROLES)
        record = ctx.management.create_eval_run(body.dataset, body.graph_version)
        return EvalRunCreateResponse(id=record.id, status=record.status)

    # --- settings ---

    @app.get("/api/v1/settings/silences", response_model=ListPage[SilenceView])
    async def list_silences(
        user: Annotated[AuthUser, Depends(require_user)],
        limit: int = 50,
        cursor: str | None = None,
    ) -> ListPage[SilenceView]:
        ensure_capability(user, ADMIN_ROLES)
        records = ctx.management.list_silences()
        page, next_cursor = paginate(records, limit=limit, cursor=cursor)
        return ListPage[SilenceView](
            items=[ctx.management.silence_view(record) for record in page],
            next_cursor=next_cursor,
            total=len(records),
        )

    @app.post(
        "/api/v1/settings/silences",
        status_code=201,
        response_model=SilenceCreateResponse,
    )
    async def create_silence(
        body: SilenceCreateRequest,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> SilenceCreateResponse:
        ensure_capability(user, ADMIN_ROLES)
        record = ctx.management.create_silence(body, created_by=user.name)
        await ctx.auditor.log(
            action="silence.created",
            actor=user.name,
            payload={"silence_id": record.id, "reason": record.reason},
            ts=ctx.clock(),
        )
        return SilenceCreateResponse(id=record.id)

    @app.delete("/api/v1/settings/silences/{id}", status_code=204)
    async def delete_silence(
        id: str,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> Response:
        ensure_capability(user, ADMIN_ROLES)
        ctx.management.delete_silence(id)
        await ctx.auditor.log(
            action="silence.deleted",
            actor=user.name,
            payload={"silence_id": id},
            ts=ctx.clock(),
        )
        return Response(status_code=204)

    @app.get("/api/v1/settings/users", response_model=ListPage[UserView])
    async def list_users(
        user: Annotated[AuthUser, Depends(require_user)],
        limit: int = 50,
        cursor: str | None = None,
    ) -> ListPage[UserView]:
        ensure_capability(user, ADMIN_ROLES)
        users = [
            UserView(id=item.id, name=item.name, roles=list(item.roles))
            for item in ctx.auth.list_users()
        ]
        page, next_cursor = paginate(users, limit=limit, cursor=cursor)
        return ListPage[UserView](
            items=page, next_cursor=next_cursor, total=len(users)
        )

    @app.put("/api/v1/settings/users/{id}", response_model=UserRolesResponse)
    async def update_user_roles(
        id: str,
        body: UserRolesUpdate,
        user: Annotated[AuthUser, Depends(require_user)],
    ) -> UserRolesResponse:
        ensure_capability(user, ADMIN_ROLES)
        updated = ctx.auth.update_roles(id, body.roles)
        await ctx.auditor.log(
            action="user.roles_updated",
            actor=user.name,
            payload={"user_id": updated.id, "roles": list(updated.roles)},
            ts=ctx.clock(),
        )
        return UserRolesResponse(id=updated.id, roles=list(updated.roles))

    @app.get("/api/v1/settings/channels", response_model=ListPage[ChannelsView])
    async def list_channels(
        user: Annotated[AuthUser, Depends(require_user)],
        limit: int = 50,
        cursor: str | None = None,
    ) -> ListPage[ChannelsView]:
        ensure_capability(user, ADMIN_ROLES)
        channels = [
            ChannelsView(**entry) for entry in ctx.management.list_channels()
        ]
        page, next_cursor = paginate(channels, limit=limit, cursor=cursor)
        return ListPage[ChannelsView](
            items=page, next_cursor=next_cursor, total=len(channels)
        )


def _authenticate(
    auth: AuthService,
    authorization: str | None,
    cookie_token: str | None = None,
    *,
    required: bool,
) -> AuthUser | None:
    if not authorization:
        if cookie_token:
            return auth.authenticate(cookie_token)
        if required:
            raise ApiError(401, "ERR_AUTH", "missing bearer token")
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ApiError(401, "ERR_AUTH", "invalid authorization header")
    return auth.authenticate(token)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _optional_hypothesis(value: object) -> Hypothesis | None:
    if value is None:
        return None
    return _coerce_hypothesis(value)


def _optional_plan(value: object) -> ActionPlan | None:
    if value is None:
        return None
    return _coerce_plan(value)


async def _expire_pending_approvals(
    ctx: ApiContext, incident_id: str, *, actor: str
) -> None:
    from opspilot.approvals import approval_updated_event

    now = ctx.clock()
    for record in await ctx.approval_store.list_all():
        if record.incident_id != incident_id or record.status != "pending":
            continue
        updated = await ctx.approval_store.expire(
            record.id,
            expected_version=record.version,
            decided_by=actor,
            decided_at=now,
        )
        if updated is not None:
            ctx.broker.publish("approval.updated", approval_updated_event(updated, now=now))


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError):
        return False
    return True


async def _require_incident(ctx: ApiContext, incident_id: str) -> IncidentRow:
    if not _is_uuid(incident_id):
        raise ApiError(404, "ERR_NOT_FOUND", f"incident {incident_id} not found")
    row = await ctx.ingest_store.get_incident(incident_id)
    if row is not None:
        return row
    runtime = ctx.incidents.get(incident_id)
    if runtime is not None:
        return IncidentRow(
            id=runtime.incident_id,
            title=runtime.title,
            status=runtime.progress[-1] if runtime.progress else "triage",
            severity=runtime.severity,
            thread_id=runtime.thread_id,
            created_at=runtime.created_at,
            updated_at=runtime.updated_at,
        )
    raise ApiError(404, "ERR_NOT_FOUND", f"incident {incident_id} not found")


async def _state_values(ctx: ApiContext, incident_id: str) -> dict[str, Any]:
    if ctx.graph is None:
        return {}
    try:
        return await ctx.snapshot_values(incident_id)
    except Exception:
        return {}


async def _incident_for_approval(
    ctx: ApiContext,
    record: Any,
    row: IncidentRow | None,
    values: dict[str, Any],
) -> IncidentView:
    status = str(
        row.status
        if row is not None
        else values.get("status", "awaiting_approval")
    )
    risk = values.get("risk_level", row.risk_level if row is not None else record.risk_level)
    root = _optional_hypothesis(values.get("root_cause"))
    runtime = ctx.incidents.get(record.incident_id)
    if row is not None:
        return IncidentView(
            incident_id=row.id,
            title=row.title or f"incident {row.id}",
            status=status,
            risk_level=cast(RiskLevel | None, risk if risk in RISK_LEVELS else None),
            severity=row.severity,
            root_cause_id=root.id if root is not None else row.root_cause_id,
            thread_id=row.thread_id,
            created_at=row.created_at,
            updated_at=runtime.updated_at if runtime is not None else row.updated_at,
        )
    return IncidentView(
        incident_id=record.incident_id,
        title=f"incident {record.incident_id}",
        status=status,
        risk_level=cast(RiskLevel | None, risk if risk in RISK_LEVELS else None),
        severity=cast(Severity | None, None),
        root_cause_id=root.id if root is not None else None,
        thread_id=record.incident_id,
        created_at=record.created_at,
        updated_at=record.created_at,
    )


def _execution_from_state(
    incident_id: str, values: dict[str, Any]
) -> ActionExecutionView | None:
    raw = values.get("execution")
    if raw is None:
        return None
    execution = _coerce_execution(raw)
    plan = _optional_plan(values.get("plan"))
    plan_version = values.get("plan_version")
    if not isinstance(plan_version, int) or isinstance(plan_version, bool):
        plan_version = plan.plan_version if plan is not None else 1
    from opspilot.models import plan_id_for

    plan_id = plan_id_for(incident_id, plan_version)
    key = (
        execution.idempotency_key
        or f"{incident_id}:{execution.action_id}:{execution.attempt}"
    )
    now = datetime.now(UTC)
    return ActionExecutionView(
        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"opspilot:execution:{key}")),
        plan_id=plan_id,
        incident_id=incident_id,
        idempotency_key=key,
        attempt=execution.attempt,
        action_id=execution.action_id,
        status=execution.status,
        result=dict(execution.result),
        started_at=now,
        finished_at=now,
    )


def _timeline_summary(action: str, payload: dict[str, object] | None) -> str:
    if payload:
        reason = payload.get("reason")
        if isinstance(reason, str) and reason:
            return reason
        decision = payload.get("decision")
        if isinstance(decision, str) and decision:
            return decision
    return action


async def _compute_stats(
    ctx: ApiContext,
    from_: datetime | None,
    to: datetime | None,
    services: list[str],
    interval: str,
) -> StatsResponse:
    now = ctx.clock()
    end = _aware(to) if to is not None else now
    start = _aware(from_) if from_ is not None else end - timedelta(hours=24)
    if start > end:
        raise ApiError(400, "ERR_INVALID", "from must be before to")
    service_set = set(services)
    alerts = [
        record
        for record in await ctx.ingest_store.list_alerts()
        if start <= record.last_seen <= end
        and (not service_set or record.service in service_set)
    ]
    incidents = [
        row
        for row in await ctx.ingest_store.list_incidents()
        if start <= row.updated_at <= end
    ]
    approvals = await ctx.approval_store.list_all()
    pending = sum(1 for item in approvals if item.status == "pending")
    executions = await ctx.execution_store.list_all()
    execution_results: dict[str, int] = {}
    for execution in executions:
        execution_results[execution.status] = execution_results.get(execution.status, 0) + 1
    active_alerts = sum(1 for record in alerts if record.status != "resolved")
    severity_counts = {
        "critical": sum(1 for record in alerts if record.severity == "critical"),
        "warning": sum(1 for record in alerts if record.severity == "warning"),
        "info": sum(1 for record in alerts if record.severity == "info"),
    }
    open_incidents = sum(
        1 for row in incidents if row.status not in TERMINAL_INCIDENT_STATUSES
    )
    terminal_incidents = [
        row for row in incidents if row.status in TERMINAL_INCIDENT_STATUSES
    ]
    done_incidents = [row for row in incidents if row.status == "done"]
    if terminal_incidents:
        automation_rate = len(done_incidents) / len(terminal_incidents)
    else:
        automation_rate = 0.0
    mttr = 0
    if done_incidents:
        durations = [
            max(0.0, (row.updated_at - row.created_at).total_seconds())
            for row in done_incidents
        ]
        mttr = int(sum(durations) / len(durations))
    total_events = sum(record.count for record in alerts)
    repeated = sum(record.count - 1 for record in alerts)
    suppressed = sum(1 for record in alerts if record.status == "suppressed")
    noise_rate = (
        min(1.0, (repeated + suppressed) / total_events) if total_events else 0.0
    )
    decided_latencies = sorted(
        max(0.0, (item.decided_at - item.created_at).total_seconds())
        for item in approvals
        if item.decided_at is not None
    )
    p95 = 0
    if decided_latencies:
        index = min(
            len(decided_latencies) - 1,
            max(0, int(len(decided_latencies) * 0.95 + 0.999999) - 1),
        )
        p95 = int(decided_latencies[index])
    service_counts: dict[str, int] = {}
    for record in alerts:
        service_counts[record.service] = service_counts.get(record.service, 0) + 1
    top_services = [
        {"service": service, "count": count}
        for service, count in sorted(
            service_counts.items(), key=lambda item: (-item[1], item[0])
        )[:5]
    ]
    bucket_seconds = INTERVAL_SECONDS[interval]
    buckets: list[dict[str, object]] = []
    cursor = start
    while cursor < end and len(buckets) < 500:
        bucket_end = min(end, cursor + timedelta(seconds=bucket_seconds))
        count = sum(
            1
            for record in alerts
            if cursor <= record.last_seen < bucket_end
        )
        buckets.append({"ts": cursor.isoformat(), "count": count})
        cursor = bucket_end
    payload = StatsResponse(
        window=StatsWindow(
            **{"from": start, "to": end, "interval": interval}
        ),
        kpi=KpiInfo(
            active_alerts=active_alerts,
            alerts_by_severity=AlertsBySeverity(**severity_counts),
            open_incidents=open_incidents,
            pending_approvals=pending,
            automation_rate=round(automation_rate, 4),
            mttr_seconds=mttr,
            noise_reduction_rate=round(noise_rate, 4),
            approval_latency_seconds_p95=p95,
            cost=CostInfo(tokens_total=0, usd_total=0.0),
        ),
        series=SeriesInfo(
            alerts=buckets,
            top_services=top_services,
            execution_results=execution_results,
        ),
        quality=None,
    )
    return payload


__all__ = ["register_routes"]
