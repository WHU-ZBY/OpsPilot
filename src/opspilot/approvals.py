"""Approval service: open paused approvals, lock decisions, resume the graph (design 11)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from opspilot.agents.gate import EditValidationError, build_edited_plan
from opspilot.auditor import AuditLogger
from opspilot.graph.builder import SpineCompiledGraph
from opspilot.models import ActionPlan, ApprovalDecision, RiskLevel, plan_id_for
from opspilot.observability.tracing import Tracer, record_span, trace_scope
from opspilot.settings import Settings
from opspilot.state import IncidentState
from opspilot.storage.approvals import (
    ApprovalRecord,
    ApprovalRiskLevel,
    ApprovalStatus,
    ApprovalStore,
)

EventPublisher = Callable[[str, dict[str, Any]], object]
Clock = Callable[[], datetime]

_STATUS_FOR_ACTION: dict[str, ApprovalStatus] = {
    "approve": "approved",
    "edit": "edited",
    "reject": "rejected",
}


class ApprovalError(Exception):
    """Base error carrying the API error code convention."""

    code = "ERR_APPROVAL"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ApprovalNotFoundError(ApprovalError):
    code = "ERR_NOT_FOUND"


class ApprovalConflictError(ApprovalError):
    code = "ERR_CONFLICT"


class ApprovalEditError(ApprovalError):
    code = "ERR_EDIT"


class DecisionResumer(Protocol):
    async def resume(self, incident_id: str, decision: ApprovalDecision) -> IncidentState: ...


@dataclass(frozen=True)
class SlaPolicy:
    """SLA windows per risk level (design 11 §10, §12)."""

    l1_seconds: float = 1800.0
    l2_seconds: float = 900.0

    def __post_init__(self) -> None:
        if self.l1_seconds <= 0 or self.l2_seconds <= 0:
            raise ValueError("SLA windows must be positive")

    def seconds_for(self, risk_level: ApprovalRiskLevel) -> float:
        return self.l1_seconds if risk_level == "L1" else self.l2_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> SlaPolicy:
        return cls(
            l1_seconds=settings.approval_sla_l1_s,
            l2_seconds=settings.approval_sla_l2_s,
        )


@dataclass(frozen=True)
class DecisionOutcome:
    approval: ApprovalRecord
    incident_status: str
    resumed: bool
    next_approval: ApprovalRecord | None = None


def thread_config(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}}


def approval_updated_event(
    record: ApprovalRecord,
    *,
    now: datetime,
) -> dict[str, Any]:
    remaining = max(0, int((record.sla_deadline - now).total_seconds()))
    payload: dict[str, Any] = {
        "approval_id": record.id,
        "status": record.status,
        "risk_level": record.risk_level,
        "sla_remaining_seconds": remaining,
    }
    if record.decision is not None:
        payload["decision"] = record.decision
    if record.decided_by is not None:
        payload["decided_by"] = record.decided_by
    return payload


class ApprovalService:
    """Coordinates approvals rows with graph interrupts and resume (design 11 §7.3)."""

    def __init__(
        self,
        store: ApprovalStore,
        *,
        graph: SpineCompiledGraph | None = None,
        publisher: EventPublisher | None = None,
        auditor: AuditLogger | None = None,
        clock: Clock | None = None,
        policy: SlaPolicy | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        self._store = store
        self._graph = graph
        self._publisher = publisher
        self._auditor = auditor
        self._clock = clock if clock is not None else _utc_now
        self._policy = policy if policy is not None else SlaPolicy()
        self._tracer = tracer

    @property
    def store(self) -> ApprovalStore:
        return self._store

    @property
    def policy(self) -> SlaPolicy:
        return self._policy

    async def open_approval(
        self,
        incident_id: str,
        plan: ActionPlan,
        risk_level: RiskLevel,
        *,
        plan_version: int | None = None,
        incident_title: str = "",
        now: datetime | None = None,
    ) -> ApprovalRecord:
        if risk_level not in ("L1", "L2"):
            raise ValueError(f"approval requires L1/L2 risk, got {risk_level!r}")
        version = plan_version if plan_version is not None else plan.plan_version
        plan_id = plan_id_for(incident_id, version)
        existing = await self._store.find_pending(incident_id, plan_id)
        if existing is not None:
            return existing
        current = now if now is not None else self._clock()
        deadline = current + timedelta(seconds=self._policy.seconds_for(risk_level))
        record = ApprovalRecord(
            id=str(uuid.uuid4()),
            incident_id=incident_id,
            plan_id=plan_id,
            status="pending",
            risk_level=risk_level,
            version=0,
            sla_deadline=deadline,
            next_check_at=deadline,
            created_at=current,
        )
        created = await self._store.create(record)
        if created.id != record.id:
            return created
        payload = created.model_dump(mode="json")
        payload["action_id"] = plan.action_id
        payload["incident_title"] = incident_title
        payload["sla_remaining_seconds"] = max(
            0, int((created.sla_deadline - current).total_seconds())
        )
        self._emit("approval.created", payload)
        record_span(
            "approval.open",
            "approval",
            attrs={
                "ops.approval.risk_level": created.risk_level,
                "ops.approval.status": "pending",
                "ops.approval.plan_action": plan.action_id,
            },
            start=current,
            end=current,
            trace_id=f"trace-{incident_id}",
            tracer=self._tracer,
        )
        return created

    async def start_incident(self, initial_state: IncidentState) -> IncidentState:
        if self._graph is None:
            raise RuntimeError("graph is required to start incidents")
        incident_id = initial_state.get("incident_id", "")
        thread_id = initial_state.get("thread_id", incident_id)
        if thread_id != incident_id:
            raise ValueError("thread_id must equal incident_id for HITL resume")
        config = thread_config(thread_id)
        await self._graph.ainvoke(initial_state, config=config)
        state, paused = await self._settle_pause(config)
        if paused:
            await self._open_for_state(state.get("incident_id", incident_id), state)
        return state

    async def recover_incident(self, incident_id: str) -> IncidentState:
        """Reconcile a paused thread after a crash between checkpoint and approval creation."""
        if self._graph is None:
            raise RuntimeError("graph is required to recover incidents")
        state, paused = await self._settle_pause(thread_config(incident_id))
        if paused:
            await self._open_for_state(incident_id, state)
        return state

    async def decide(
        self,
        approval_id: str,
        *,
        expected_version: int,
        decision: ApprovalDecision,
        reason: str = "",
    ) -> DecisionOutcome:
        if self._graph is None:
            raise RuntimeError("graph is required to decide approvals")
        if decision.action == "escalate":
            raise ValueError("escalate is reserved for the SLA sweeper")
        record = await self._store.get(approval_id)
        if record is None:
            raise ApprovalNotFoundError(f"approval {approval_id} not found")
        if decision.action == "edit":
            try:
                await self._validate_edit(record, decision)
            except ApprovalEditError as exc:
                await self._log_audit(
                    "approval.edit_rejected",
                    decision.by,
                    record.incident_id,
                    {"approval_id": record.id, "reason": str(exc)},
                )
                raise
        payload: dict[str, object] | None = None
        if reason or decision.edits is not None:
            payload = {}
            if reason:
                payload["reason"] = reason
            if decision.edits is not None:
                payload["edits"] = dict(decision.edits)
        updated = await self._store.decide(
            approval_id,
            expected_version=expected_version,
            status=_STATUS_FOR_ACTION[decision.action],
            decision=decision.action,
            decided_by=decision.by,
            decision_payload=payload,
            decided_at=decision.ts,
        )
        if updated is None:
            raise ApprovalConflictError(
                f"approval {approval_id} is not pending at version {expected_version}"
            )
        decided_at = updated.decided_at or self._clock()
        record_span(
            "approval.decide",
            "approval",
            attrs={
                "ops.approval.decision": decision.action,
                "ops.approval.risk_level": updated.risk_level,
                "ops.approval.status": updated.status,
                "ops.hitl.pending_age_s": max(
                    0.0, (decided_at - record.created_at).total_seconds()
                ),
            },
            start=record.created_at,
            end=decided_at,
            trace_id=f"trace-{updated.incident_id}",
            tracer=self._tracer,
        )
        config = thread_config(updated.incident_id)
        scope = (
            trace_scope(self._tracer, f"trace-{updated.incident_id}")
            if self._tracer is not None
            else nullcontext()
        )
        with scope:
            await self._graph.ainvoke(Command(resume=decision), config=config)
            state, paused = await self._settle_pause(config)
        incident_status = str(state.get("status", ""))
        audit_payload: dict[str, object] = {
            "approval_id": updated.id,
            "plan_id": updated.plan_id,
            "decision": decision.action,
            "version": updated.version,
            "expected_version": expected_version,
        }
        if reason:
            audit_payload["reason"] = reason
        if decision.edits is not None:
            audit_payload["edits"] = dict(decision.edits)
        await self._log_audit(
            f"approval.{decision.action}",
            decision.by,
            updated.incident_id,
            audit_payload,
        )
        self._emit("approval.updated", approval_updated_event(updated, now=self._clock()))
        next_approval = (
            await self._open_for_state(updated.incident_id, state) if paused else None
        )
        return DecisionOutcome(
            approval=updated,
            incident_status=incident_status,
            resumed=True,
            next_approval=next_approval,
        )

    async def resume(self, incident_id: str, decision: ApprovalDecision) -> IncidentState:
        if self._graph is None:
            raise RuntimeError("graph is required to resume incidents")
        config = thread_config(incident_id)
        snapshot = await self._graph.aget_state(config)
        if getattr(snapshot, "interrupts", ()):
            await self._graph.ainvoke(Command(resume=decision), config=config)
            snapshot = await self._graph.aget_state(config)
        await self._log_audit(
            f"approval.{decision.action}",
            decision.by,
            incident_id,
            {"decision": decision.action},
        )
        return cast(IncidentState, snapshot.values)

    async def _validate_edit(
        self, record: ApprovalRecord, decision: ApprovalDecision
    ) -> None:
        if self._graph is None:
            return
        snapshot = await self._graph.aget_state(thread_config(record.incident_id))
        values = dict(snapshot.values)
        plan = values.get("plan")
        if not isinstance(plan, ActionPlan):
            return
        previous_risk = values.get("risk_level")
        risk: RiskLevel = (
            previous_risk if previous_risk in ("L0", "L1", "L2") else plan.risk_level
        )
        version = int(values.get("plan_version", plan.plan_version)) + 1
        try:
            build_edited_plan(
                plan,
                decision.edits or {},
                previous_risk=risk,
                plan_version=version,
            )
        except EditValidationError as exc:
            raise ApprovalEditError(str(exc)) from exc

    def emit(self, event: str, data: dict[str, Any]) -> None:
        self._emit(event, data)

    def _emit(self, event: str, data: dict[str, Any]) -> None:
        if self._publisher is not None:
            self._publisher(event, data)

    async def _log_audit(
        self,
        action: str,
        actor: str,
        incident_id: str,
        payload: dict[str, object],
    ) -> None:
        if self._auditor is not None:
            await self._auditor.log(
                action=action,
                actor=actor,
                incident_id=incident_id,
                thread_id=incident_id,
                payload=payload,
                ts=self._clock(),
            )

    async def _settle_pause(self, config: RunnableConfig) -> tuple[IncidentState, bool]:
        if self._graph is None:
            raise RuntimeError("graph is required")
        snapshot = await self._graph.aget_state(config)
        paused = bool(getattr(snapshot, "interrupts", ()))
        return cast(IncidentState, dict(snapshot.values)), paused

    async def _open_for_state(
        self, incident_id: str, state: IncidentState
    ) -> ApprovalRecord | None:
        plan = state.get("plan")
        risk = state.get("risk_level")
        if not isinstance(plan, ActionPlan):
            return None
        if risk not in ("L1", "L2"):
            return None
        return await self.open_approval(
            incident_id,
            plan,
            risk,
            plan_version=state.get("plan_version", plan.plan_version),
        )


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "ApprovalConflictError",
    "ApprovalEditError",
    "ApprovalError",
    "ApprovalNotFoundError",
    "ApprovalService",
    "DecisionOutcome",
    "DecisionResumer",
    "EventPublisher",
    "SlaPolicy",
    "approval_updated_event",
    "plan_id_for",
    "thread_config",
]
