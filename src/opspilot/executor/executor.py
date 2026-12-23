"""Idempotent executor: dry-run guard → sandbox → executed_store record + audit."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from opspilot.agents.risk import risk_rank
from opspilot.auditor import (
    AuditEntry,
    AuditSink,
    AuditWriteError,
    default_auditor,
)
from opspilot.executor.catalog import (
    build_execute_guard,
    impact_for,
    rollback_policy_for,
)
from opspilot.executor.keys import execution_attempt, idempotency_key
from opspilot.executor.sandbox import (
    SandboxError,
    SandboxLimits,
    ServiceState,
    SimulatedCluster,
    SimulatedSandbox,
)
from opspilot.executor.store import (
    ExecutionRecord,
    ExecutionStore,
    PostgresExecutionStore,
)
from opspilot.models import ActionPlan, ExecutionResult, NodeError, plan_id_for
from opspilot.observability.tracing import record_span
from opspilot.settings import Settings, get_settings
from opspilot.state import IncidentState
from opspilot.storage.sql import AsyncpgSqlExecutor
from opspilot.tools.guard import PolicyError, ToolGuard

ExecuteRoute = Literal["verify", "finalize"]


@dataclass(frozen=True)
class DryRunResult:
    ok: bool
    impact: str = ""
    code: str | None = None
    reason: str = ""
    params: dict[str, object] = field(default_factory=dict)


class Executor:
    """Executes approved plans exactly once per deterministic idempotency key."""

    def __init__(
        self,
        store: ExecutionStore,
        sandbox: SimulatedSandbox,
        *,
        guard: ToolGuard | None = None,
        allowed_services: Sequence[str] = ("svc-a",),
        allowed_namespaces: Sequence[str] = ("prod",),
        max_replicas: int = 10,
        audit: AuditSink | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._sandbox = sandbox
        self._guard = guard if guard is not None else build_execute_guard()
        self._allowed_services = set(allowed_services)
        self._allowed_namespaces = set(allowed_namespaces)
        self._max_replicas = max_replicas
        self._audit = audit
        self._clock = clock if clock is not None else _utc_now
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def store(self) -> ExecutionStore:
        return self._store

    @property
    def sandbox(self) -> SimulatedSandbox:
        return self._sandbox

    @property
    def audit(self) -> AuditSink | None:
        return self._audit

    def dry_run(self, plan: ActionPlan) -> DryRunResult:
        """Validate whitelist/args/scope/risk without side effects."""
        try:
            spec, validated = self._guard.authorize(plan.action_id, plan.params)
        except PolicyError as exc:
            return DryRunResult(ok=False, code=exc.code, reason=str(exc))
        service = validated.get("service")
        if isinstance(service, str) and service not in self._allowed_services:
            return DryRunResult(
                ok=False,
                code="SEC_DEPUTY",
                reason=f"service {service!r} not allowed",
            )
        namespace = validated.get("namespace")
        if isinstance(namespace, str) and namespace not in self._allowed_namespaces:
            return DryRunResult(
                ok=False,
                code="SEC_DEPUTY",
                reason=f"namespace {namespace!r} not allowed",
            )
        if risk_rank(plan.risk_level) < risk_rank(spec.risk):
            return DryRunResult(
                ok=False,
                code="SEC_DEPUTY",
                reason=f"plan risk {plan.risk_level} below action floor {spec.risk}",
            )
        if "replicas" in validated:
            replicas = _parse_int(validated.get("replicas"))
            if replicas is None or replicas < 1 or replicas > self._max_replicas:
                raw_replicas = validated.get("replicas")
                return DryRunResult(
                    ok=False,
                    code="SEC_DEPUTY",
                    reason=(
                        f"replicas {raw_replicas!r} outside 1..{self._max_replicas}"
                    ),
                )
        return DryRunResult(
            ok=True,
            impact=impact_for(plan.action_id, validated),
            params=validated,
        )

    async def execute(self, state: IncidentState) -> IncidentState:
        """Graph node: idempotent execution keyed by incident+action+attempt."""
        plan = state.get("plan")
        if plan is None:
            return self._failure("ERR_EXEC", "plan is missing")
        incident_id = state.get("incident_id", "")
        attempt = execution_attempt(state)
        key = idempotency_key(incident_id, plan.action_id, attempt)
        async with self._lock_for(key):
            existing = await self._store.get(key)
            if existing is not None:
                return await self._reuse(state, existing)
            dry = self.dry_run(plan)
            if not dry.ok:
                code = dry.code or "SEC_DEPUTY"
                record_span(
                    "executor.rejected",
                    "tool",
                    attrs={
                        "gen_ai.operation.name": "execute_tool",
                        "ops.tool": plan.action_id,
                        "ops.execution.status": "rejected",
                        "error.type": code,
                    },
                    start=self._clock(),
                    end=self._clock(),
                    status="error",
                    error=dry.reason,
                    trace_id=f"trace-{incident_id}",
                )
                audit_error = await self._emit_checked(
                    "execute_rejected",
                    incident_id,
                    {"action_id": plan.action_id, "code": code, "reason": dry.reason},
                )
                if audit_error is not None:
                    return {"status": "escalated", "errors": [audit_error]}
                return {
                    "status": "escalated",
                    "errors": [
                        NodeError(node="execute", kind=code, message=dry.reason)
                    ],
                }
            started = self._clock()
            record = ExecutionRecord(
                id=str(uuid.uuid4()),
                plan_id=plan_id_for(incident_id, attempt),
                incident_id=incident_id,
                idempotency_key=key,
                attempt=attempt,
                action_id=plan.action_id,
                status="running",
                result={},
                started_at=started,
                finished_at=None,
            )
            try:
                await self._emit(
                    "execution_requested",
                    incident_id,
                    {
                        "idempotency_key": key,
                        "action_id": plan.action_id,
                        "attempt": attempt,
                        "impact": dry.impact,
                    },
                )
            except AuditWriteError as exc:
                return {
                    "status": "escalated",
                    "errors": [
                        NodeError(node="execute", kind="ERR_AUDIT", message=str(exc))
                    ],
                }
            if not await self._store.claim(record):
                existing = await self._store.get(key)
                if existing is not None:
                    return await self._reuse(state, existing)
                return self._failure("ERR_EXEC", "execution claim failed")
            sandbox_started = datetime.now(UTC)
            try:
                result = await self._sandbox.run(plan.action_id, dry.params, key)
            except SandboxError as exc:
                record_span(
                    f"executor.{plan.action_id}",
                    "tool",
                    attrs={
                        "gen_ai.operation.name": "execute_tool",
                        "ops.tool": plan.action_id,
                        "ops.execution.status": "rolled_back",
                        "error.type": exc.code,
                    },
                    start=sandbox_started,
                    end=datetime.now(UTC),
                    status="error",
                    error=str(exc),
                    trace_id=f"trace-{incident_id}",
                )
                rollback = {
                    "action_id": rollback_policy_for(plan.action_id),
                    "restored": exc.restored,
                }
                payload: dict[str, object] = {
                    "error": str(exc),
                    "rollback": rollback,
                }
                await self._store.finish(
                    key,
                    status="rolled_back",
                    result=payload,
                    finished_at=self._clock(),
                )
                execution = ExecutionResult(
                    status="rolled_back",
                    action_id=plan.action_id,
                    attempt=attempt,
                    result=payload,
                    idempotency_key=key,
                )
                errors = [
                    NodeError(node="execute", kind=exc.code, message=str(exc))
                ]
                audit_error = await self._emit_checked(
                    "execution_rolled_back",
                    incident_id,
                    {
                        "idempotency_key": key,
                        "action_id": plan.action_id,
                        "code": exc.code,
                        "rollback": rollback,
                    },
                )
                if audit_error is not None:
                    errors.append(audit_error)
                return {
                    "execution": execution,
                    "status": "escalated",
                    "errors": errors,
                }
            await self._store.finish(
                key,
                status="succeeded",
                result=result,
                finished_at=self._clock(),
            )
            record_span(
                f"executor.{plan.action_id}",
                "tool",
                attrs={
                    "gen_ai.operation.name": "execute_tool",
                    "ops.tool": plan.action_id,
                    "ops.execution.status": "succeeded",
                    "ops.execution.impact": dry.impact,
                },
                start=sandbox_started,
                end=datetime.now(UTC),
                status="ok",
                trace_id=f"trace-{incident_id}",
            )
            execution = ExecutionResult(
                status="succeeded",
                action_id=plan.action_id,
                attempt=attempt,
                result=result,
                idempotency_key=key,
            )
            try:
                await self._emit(
                    "executed",
                    incident_id,
                    {
                        "idempotency_key": key,
                        "action_id": plan.action_id,
                        "attempt": attempt,
                        "impact": dry.impact,
                    },
                )
            except AuditWriteError as exc:
                return {
                    "execution": execution,
                    "status": "escalated",
                    "errors": [
                        NodeError(node="execute", kind="ERR_AUDIT", message=str(exc))
                    ],
                }
            return {"execution": execution, "status": "verifying"}

    def route(self, state: IncidentState) -> ExecuteRoute:
        execution = state.get("execution")
        if execution is not None and execution.status == "succeeded":
            return "verify"
        return "finalize"

    async def _reuse(
        self, state: IncidentState, record: ExecutionRecord
    ) -> IncidentState:
        incident_id = state.get("incident_id", "")
        audit_error = await self._emit_checked(
            "execution_reused",
            incident_id,
            {
                "idempotency_key": record.idempotency_key,
                "action_id": record.action_id,
                "status": record.status,
            },
        )
        if audit_error is not None:
            return {"status": "escalated", "errors": [audit_error]}
        if record.status == "succeeded":
            exec_status: Literal["succeeded", "failed", "rolled_back", "skipped"] = (
                "succeeded"
            )
            outcome: Literal["verifying", "escalated"] = "verifying"
        elif record.status == "rolled_back":
            exec_status = "rolled_back"
            outcome = "escalated"
        elif record.status == "failed":
            exec_status = "failed"
            outcome = "escalated"
        else:
            exec_status = "skipped"
            outcome = "escalated"
        execution = ExecutionResult(
            status=exec_status,
            action_id=record.action_id,
            attempt=record.attempt,
            result=dict(record.result),
            idempotency_key=record.idempotency_key,
        )
        updates: IncidentState = {"execution": execution, "status": outcome}
        if outcome == "escalated":
            updates["errors"] = [
                NodeError(
                    node="execute",
                    kind="ERR_EXEC",
                    message=f"reused {record.status} execution {record.idempotency_key}",
                )
            ]
        return updates

    def _failure(self, kind: str, message: str) -> IncidentState:
        return {
            "status": "escalated",
            "errors": [NodeError(node="execute", kind=kind, message=message)],
        }

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def _emit_checked(
        self, action: str, incident_id: str, payload: dict[str, object]
    ) -> NodeError | None:
        try:
            await self._emit(action, incident_id, payload)
        except AuditWriteError as exc:
            return NodeError(node="execute", kind="ERR_AUDIT", message=str(exc))
        return None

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


def _parse_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def default_executor(settings: Settings | None = None) -> Executor:
    """Build the production executor backed by Postgres execution records."""
    cfg = settings if settings is not None else get_settings()
    cluster = SimulatedCluster(
        {name: ServiceState() for name in cfg.exec_allowed_services}
    )
    sandbox = SimulatedSandbox(
        cluster,
        limits=SandboxLimits(
            timeout_s=cfg.exec_sandbox_timeout_s,
            max_replicas=cfg.exec_max_replicas,
            egress_allowlist=tuple(cfg.exec_allowed_services),
        ),
    )
    return Executor(
        PostgresExecutionStore(AsyncpgSqlExecutor(cfg.database_url)),
        sandbox,
        allowed_services=cfg.exec_allowed_services,
        allowed_namespaces=cfg.exec_allowed_namespaces,
        max_replicas=cfg.exec_max_replicas,
        audit=default_auditor(cfg),
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "DryRunResult",
    "ExecuteRoute",
    "Executor",
    "default_executor",
    "impact_for",
    "rollback_policy_for",
]
