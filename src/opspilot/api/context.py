"""Shared runtime context for REST/SSE routes: services, graph and ingest orchestration."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from redis.asyncio import Redis

from opspilot.api.auth import AuthService
from opspilot.api.events import EventBroker
from opspilot.api.idempotency import IdempotencyStore
from opspilot.api.management import ManagementStore
from opspilot.api.schemas import ActionExecutionView, DepsInfo
from opspilot.api.views import alert_view
from opspilot.approvals import ApprovalService, thread_config
from opspilot.auditor import Auditor
from opspilot.executor.store import ExecutionStore
from opspilot.graph import SpineCompiledGraph, run_incident
from opspilot.ingest import Ingestor
from opspilot.ingest.pipeline import title_for
from opspilot.ingest.store import IngestStore
from opspilot.memory import MemoryService
from opspilot.models import AlertEvent, ExecutionResult, Severity, plan_id_for
from opspilot.models.ingest import IngestResult
from opspilot.observability.tracing import Tracer, record_span, trace_scope
from opspilot.settings import Settings
from opspilot.state import IncidentState
from opspilot.storage.approvals import ApprovalStore

logger = structlog.get_logger(__name__)


@dataclass
class IncidentRuntime:
    incident_id: str
    thread_id: str
    title: str
    severity: Severity
    created_at: datetime
    updated_at: datetime
    progress: list[str] = field(default_factory=list)
    override_status: str | None = None


@dataclass
class ApiContext:
    """Mutable service container shared across the app lifespan and route handlers."""

    auth: AuthService
    broker: EventBroker
    settings: Settings
    ingest_store: IngestStore
    approval_store: ApprovalStore
    execution_store: ExecutionStore
    auditor: Auditor
    memory: MemoryService
    management: ManagementStore
    idempotency: IdempotencyStore
    incidents: dict[str, IncidentRuntime] = field(default_factory=dict)
    graph: SpineCompiledGraph | None = None
    ingestor: Ingestor | None = None
    redis: Redis | None = None
    approval_service: ApprovalService | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    deps_check: Callable[[], Awaitable[DepsInfo]] | None = None
    tracer: Tracer = field(default_factory=Tracer)

    def require_graph(self) -> SpineCompiledGraph:
        if self.graph is None:
            raise RuntimeError("graph is not initialized")
        return self.graph

    def require_ingestor(self) -> Ingestor:
        if self.ingestor is None:
            raise RuntimeError("ingestor is not initialized")
        return self.ingestor

    def require_approval_service(self) -> ApprovalService:
        if self.approval_service is None:
            raise RuntimeError("approval service is not initialized")
        return self.approval_service

    async def ready_deps(self) -> DepsInfo:
        if self.deps_check is not None:
            return await self.deps_check()
        return DepsInfo(postgres="ok", redis="ok", worker="ok")

    async def snapshot_values(self, incident_id: str) -> dict[str, Any]:
        snapshot = await self.require_graph().aget_state(thread_config(incident_id))
        return dict(snapshot.values)

    def _status_callback(
        self, record: IncidentRuntime
    ) -> Callable[[str, str], None]:
        def callback(incident_id: str, status: str) -> None:
            record.progress.append(status)
            record.updated_at = self.clock()
            self.broker.publish(
                "incident.updated",
                {
                    "incident_id": incident_id,
                    "status": status,
                    "changed": ["status"],
                    "trace_id": f"trace-{incident_id}",
                },
            )

        return callback

    async def record_alert(self, alert: AlertEvent) -> IngestResult:
        result = await self.require_ingestor().ingest_event(alert)
        if result.accepted and not result.deduped and result.alert_id is not None:
            stored = await self.ingest_store.get_alert_by_id(result.alert_id)
            if stored is not None:
                self.broker.publish(
                    "alert.created", alert_view(stored).model_dump(mode="json")
                )
        record_span(
            "alert.ingest",
            "ingest",
            attrs={
                "ops.alert.event_id": alert.event_id,
                "ops.alert.service": alert.service,
                "ops.alert.severity": alert.severity,
                "ops.alert.accepted": result.accepted,
                "ops.alert.deduped": result.deduped,
                "ops.alert.aggregation": result.aggregation,
                "ops.alert.id": result.alert_id,
            },
            trace_id=(
                f"trace-{result.incident_id}"
                if result.incident_id is not None
                else f"alert-{result.alert_id}"
            ),
            tracer=self.tracer,
        )
        return result

    async def investigate_new_incident(
        self, alert: AlertEvent, incident_id: str
    ) -> None:
        if incident_id in self.incidents:
            return
        now = self.clock()
        record = IncidentRuntime(
            incident_id=incident_id,
            thread_id=incident_id,
            title=title_for(alert),
            severity=alert.severity,
            created_at=now,
            updated_at=now,
        )
        self.incidents[incident_id] = record
        initial_state: IncidentState = {
            "incident_id": incident_id,
            "thread_id": incident_id,
            "alert_ids": [alert.event_id],
            "state_version": 0,
            "alert": alert,
        }
        with trace_scope(self.tracer, f"trace-{incident_id}"):
            final_state = await run_incident(
                self.require_graph(),
                initial_state,
                self._status_callback(record),
            )
            final_status = final_state.get("status")
            if final_status is not None:
                await self.ingest_store.update_incident_status(
                    incident_id, status=final_status, updated_at=self.clock()
                )
            if (
                final_status == "awaiting_approval"
                and self.approval_service is not None
            ):
                await self.approval_service.recover_incident(incident_id)
        await self.publish_execution_if_present(incident_id, dict(final_state))

    async def ingest_one(self, alert: AlertEvent) -> IngestResult:
        result = await self.record_alert(alert)
        if result.aggregation == "new" and result.incident_id is not None:
            await self.investigate_new_incident(alert, result.incident_id)
        return result

    async def publish_execution_if_present(
        self, incident_id: str, values: dict[str, Any]
    ) -> ActionExecutionView | None:
        execution = values.get("execution")
        if not isinstance(execution, ExecutionResult):
            return None
        plan = values.get("plan")
        plan_version = values.get("plan_version")
        if not isinstance(plan_version, int) or isinstance(plan_version, bool):
            plan_version = plan.plan_version if plan is not None else 1
        plan_id = plan_id_for(incident_id, plan_version)
        key = (
            execution.idempotency_key
            or f"{incident_id}:{execution.action_id}:{execution.attempt}"
        )
        stored = await self.execution_store.get(key)
        now = self.clock()
        view = ActionExecutionView(
            id=(
                stored.id
                if stored is not None
                else str(
                    uuid.uuid5(uuid.NAMESPACE_URL, f"opspilot:execution:{key}")
                )
            ),
            plan_id=plan_id,
            incident_id=incident_id,
            idempotency_key=key,
            attempt=execution.attempt,
            action_id=execution.action_id,
            status=execution.status,
            result=dict(execution.result),
            started_at=stored.started_at if stored is not None else now,
            finished_at=stored.finished_at if stored is not None else now,
        )
        self.broker.publish("execution.updated", view.model_dump(mode="json"))
        return view

    async def sync_incident_status(self, incident_id: str, status: str) -> None:
        await self.ingest_store.update_incident_status(
            incident_id, status=status, updated_at=self.clock()
        )
        record = self.incidents.get(incident_id)
        if record is not None:
            if not record.progress or record.progress[-1] != status:
                record.progress.append(status)
            record.updated_at = self.clock()
            record.override_status = status
        self.broker.publish(
            "incident.updated",
            {
                "incident_id": incident_id,
                "status": status,
                "changed": ["status"],
                "trace_id": f"trace-{incident_id}",
            },
        )


def make_approval_service(
    store: ApprovalStore,
    *,
    graph: SpineCompiledGraph | None,
    broker: EventBroker,
    auditor: Auditor,
    settings: Settings,
    clock: Callable[[], datetime],
    tracer: Tracer | None = None,
) -> ApprovalService | None:
    if graph is None:
        return None
    from opspilot.approvals import SlaPolicy

    return ApprovalService(
        store,
        graph=graph,
        publisher=broker.publish,
        auditor=auditor,
        clock=clock,
        policy=SlaPolicy.from_settings(settings),
        tracer=tracer,
    )


__all__ = ["ApiContext", "IncidentRuntime", "make_approval_service"]
