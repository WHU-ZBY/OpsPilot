"""Verifier and rollback handler: recovery probe → rollback policy → escalated (FR-8)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

from opspilot.auditor import AuditEntry, AuditSink, AuditWriteError
from opspilot.executor.catalog import rollback_policy_for
from opspilot.executor.sandbox import SimulatedSandbox
from opspilot.executor.store import ExecutionStore
from opspilot.models import (
    ActionPlan,
    ExecutionResult,
    NodeError,
    VerificationResult,
)
from opspilot.state import IncidentState

VerifyRoute = Literal["finalize", "rollback"]
ProbeResult = tuple[bool, str]
Clock = Callable[[], datetime]


class RecoveryProbe(Protocol):
    async def check(
        self, plan: ActionPlan, execution: ExecutionResult
    ) -> ProbeResult: ...


@dataclass(frozen=True)
class StaticRecoveryProbe:
    """Deterministic probe for tests."""

    recovered: bool = True
    detail: str = "recovered"

    async def check(
        self, plan: ActionPlan, execution: ExecutionResult
    ) -> ProbeResult:
        del plan, execution
        return self.recovered, self.detail


class ClusterRecoveryProbe:
    """Default MVP probe backed by the simulated cluster health state."""

    def __init__(self, sandbox: SimulatedSandbox) -> None:
        self._sandbox = sandbox

    async def check(
        self, plan: ActionPlan, execution: ExecutionResult
    ) -> ProbeResult:
        del execution
        service = plan.params.get("service")
        if not isinstance(service, str) or not service:
            return True, "no service target; recovery check skipped"
        return self._sandbox.recovery_status(service)


@dataclass(frozen=True)
class Verifier:
    """Verifies post-execution recovery; failures route to the rollback node."""

    probe: RecoveryProbe

    async def verify(self, state: IncidentState) -> IncidentState:
        plan = state.get("plan")
        execution = state.get("execution")
        if plan is None or execution is None:
            return _verify_failure("missing plan or execution")
        if execution.status != "succeeded":
            return _verify_failure(f"execution status is {execution.status}")
        try:
            recovered, detail = await self.probe.check(plan, execution)
        except Exception as exc:  # probe failures are verification failures
            recovered, detail = False, f"probe error: {type(exc).__name__}: {exc}"
        if recovered:
            return {
                "verification": VerificationResult(status="recovered", detail=detail),
                "status": "done",
            }
        return _verify_failure(detail)

    def route(self, state: IncidentState) -> VerifyRoute:
        verification = state.get("verification")
        if verification is not None and verification.status == "recovered":
            return "finalize"
        return "rollback"


class RollbackHandler:
    """Applies the per-action rollback matrix and escalates the incident."""

    def __init__(
        self,
        sandbox: SimulatedSandbox,
        *,
        store: ExecutionStore | None = None,
        audit: AuditSink | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._sandbox = sandbox
        self._store = store
        self._audit = audit
        self._clock = clock if clock is not None else _utc_now

    async def rollback(self, state: IncidentState) -> IncidentState:
        plan = state.get("plan")
        execution = state.get("execution")
        if execution is not None and execution.status == "rolled_back":
            return {"execution": execution, "status": "escalated"}
        if plan is None or execution is None or execution.idempotency_key is None:
            return {
                "status": "escalated",
                "errors": [
                    NodeError(
                        node="rollback",
                        kind="ERR_ROLLBACK",
                        message="missing execution context",
                    )
                ],
            }
        rollback_policy = rollback_policy_for(plan.action_id)
        restored = False
        if rollback_policy == "restore_snapshot":
            restored = await self._sandbox.rollback(execution.idempotency_key)
        result = dict(execution.result)
        rollback = {"action_id": rollback_policy, "restored": restored}
        result["rollback"] = rollback
        updated = execution.model_copy(update={"status": "rolled_back", "result": result})
        now = self._clock()
        if self._store is not None:
            await self._store.finish(
                execution.idempotency_key,
                status="rolled_back",
                result=result,
                finished_at=now,
            )
        errors: list[NodeError] = []
        try:
            await self._emit(
                "rollback_completed",
                state.get("incident_id", ""),
                {
                    "idempotency_key": execution.idempotency_key,
                    "action_id": plan.action_id,
                    "rollback": rollback,
                },
            )
        except AuditWriteError as exc:
            errors.append(
                NodeError(node="rollback", kind="ERR_AUDIT", message=str(exc))
            )
        if rollback_policy == "restore_snapshot" and not restored:
            errors.append(
                NodeError(
                    node="rollback",
                    kind="ERR_ROLLBACK",
                    message="pre-execution snapshot not available",
                )
            )
        updates: IncidentState = {"execution": updated, "status": "escalated"}
        if errors:
            updates["errors"] = errors
        return updates

    async def _emit(
        self, action: str, incident_id: str, payload: dict[str, object]
    ) -> None:
        if self._audit is not None:
            await self._audit.record(
                AuditEntry(
                    action=action,
                    actor="system",
                    incident_id=incident_id,
                    payload=payload,
                    ts=self._clock(),
                )
            )


def _verify_failure(detail: str) -> IncidentState:
    return {
        "verification": VerificationResult(status="failed", detail=detail),
        "errors": [NodeError(node="verify", kind="ERR_VERIFY", message=detail)],
    }


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "ClusterRecoveryProbe",
    "RecoveryProbe",
    "RollbackHandler",
    "StaticRecoveryProbe",
    "Verifier",
    "VerifyRoute",
]
