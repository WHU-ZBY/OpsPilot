"""Finalize node: retrospective report, error truncation, memory and audit closeout."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, cast

from langgraph.types import Overwrite

from opspilot.auditor import AuditLogger, default_auditor
from opspilot.memory import MemoryService, default_memory_service
from opspilot.models import NodeError, RetrospectiveReport
from opspilot.settings import Settings, get_settings
from opspilot.state import IncidentState

MAX_FINALIZE_ERRORS = 20

TerminalStatus = Literal["done", "escalated", "failed"]


class Finalizer:
    """Builds the retrospective report, writes long-term memory and closes the audit trail."""

    def __init__(
        self,
        *,
        memory: MemoryService | None = None,
        auditor: AuditLogger | None = None,
        clock: Callable[[], datetime] | None = None,
        max_errors: int = MAX_FINALIZE_ERRORS,
    ) -> None:
        self._memory = memory
        self._auditor = auditor
        self._clock = clock if clock is not None else _utc_now
        self._max_errors = max_errors

    async def finalize(self, state: IncidentState) -> IncidentState:
        now = self._clock()
        incident_id = state.get("incident_id", "")
        thread_id = state.get("thread_id", incident_id)
        raw_status = state.get("status")
        status: TerminalStatus = (
            raw_status if raw_status in ("done", "escalated", "failed") else "failed"
        )
        all_errors = list(state.get("errors", []))
        truncated_errors = (
            all_errors[-self._max_errors :] if self._max_errors > 0 else []
        )
        existing_refs = list(state.get("memory_refs", []))
        audit_ref = f"audit-{incident_id}"
        report = _build_report(
            state,
            status=status,
            errors=truncated_errors,
            memory_refs=existing_refs,
            audit_ref=audit_ref,
            now=now,
        )
        memory_refs = existing_refs
        if self._memory is not None:
            written = await self._memory.remember_incident(state, report)
            memory_refs = sorted(
                set(existing_refs) | {record.id for record in written}
            )
            report = report.model_copy(update={"memory_refs": memory_refs})
        if self._auditor is not None:
            await self._auditor.log(
                action="incident.finalized",
                actor="system",
                incident_id=incident_id,
                thread_id=thread_id,
                payload={
                    "status": status,
                    "audit_ref": audit_ref,
                    "memory_refs": list(memory_refs),
                    "root_cause_id": (
                        report.root_cause.id if report.root_cause is not None else None
                    ),
                    "action_id": (
                        report.plan.action_id if report.plan is not None else None
                    ),
                    "verification": (
                        report.verification.status
                        if report.verification is not None
                        else None
                    ),
                    "errors": len(truncated_errors),
                },
                ts=now,
            )
        result: dict[str, object] = {
            "status": status,
            "audit_ref": audit_ref,
            "report": report,
            "memory_refs": memory_refs,
            "errors": Overwrite(truncated_errors),
        }
        return cast(IncidentState, result)


def _build_report(
    state: IncidentState,
    *,
    status: TerminalStatus,
    errors: list[NodeError],
    memory_refs: list[str],
    audit_ref: str,
    now: datetime,
) -> RetrospectiveReport:
    incident_id = state.get("incident_id", "")
    thread_id = state.get("thread_id", incident_id)
    evidence = state.get("evidence", [])
    root_cause = state.get("root_cause")
    plan = state.get("plan")
    approval = state.get("approval")
    execution = state.get("execution")
    verification = state.get("verification")
    parts = [f"incident {incident_id} ended {status}"]
    if root_cause is not None:
        parts.append(
            f"root cause: {root_cause.statement} "
            f"(confidence {root_cause.confidence:.2f})"
        )
    if plan is not None:
        parts.append(f"action: {plan.action_id} (risk {plan.risk_level})")
    if execution is not None:
        parts.append(f"execution: {execution.status}")
    if verification is not None:
        parts.append(f"verification: {verification.status}")
    if errors:
        parts.append(f"errors: {len(errors)} (last {errors[-1].kind})")
    confidence = state.get("confidence", 0.0)
    if confidence <= 0.0 and root_cause is not None:
        confidence = root_cause.confidence
    return RetrospectiveReport(
        incident_id=incident_id,
        thread_id=thread_id,
        status=status,
        summary="; ".join(parts),
        root_cause=root_cause,
        confidence=confidence,
        evidence_ids=[item.evidence_id for item in evidence],
        evidence_sources=[item.source_ref for item in evidence],
        plan=plan,
        approval=approval,
        execution=execution,
        verification=verification,
        errors=errors,
        memory_refs=memory_refs,
        audit_ref=audit_ref,
        generated_at=now,
    )


def default_finalizer(settings: Settings | None = None) -> Finalizer:
    """Production finalizer backed by Postgres memory + audit_log."""
    cfg = settings if settings is not None else get_settings()
    auditor = default_auditor(cfg)
    memory = default_memory_service(cfg, auditor=auditor)
    return Finalizer(memory=memory, auditor=auditor)


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "MAX_FINALIZE_ERRORS",
    "Finalizer",
    "TerminalStatus",
    "default_finalizer",
]
