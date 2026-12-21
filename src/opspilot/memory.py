"""Layered memory service: controlled writes, retrieval and permission-checked delete."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from opspilot.auditor import AuditLogger, AuditWriteError
from opspilot.models import RetrospectiveReport
from opspilot.settings import Settings, get_settings
from opspilot.state import IncidentState
from opspilot.storage.memory import (
    MemoryKind,
    MemoryRecord,
    MemoryStore,
    PostgresMemoryStore,
)
from opspilot.storage.sql import AsyncpgSqlExecutor

Clock = Callable[[], datetime]

_EPISODIC_TTL_SECONDS = 90 * 86400.0
_PROCEDURAL_TTL_SECONDS = 180 * 86400.0


class MemoryServiceError(Exception):
    code = "ERR_MEMORY"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class MemoryWriteDeniedError(MemoryServiceError):
    code = "SEC_DEPUTY"


class MemoryValidationError(MemoryServiceError):
    code = "ERR_INVALID"


class MemoryPermissionError(MemoryServiceError):
    code = "ERR_FORBIDDEN"


class MemoryNotFoundError(MemoryServiceError):
    code = "ERR_NOT_FOUND"


@dataclass(frozen=True)
class MemoryWritePolicy:
    """Write controls: only trusted writers, bounded content and per-kind TTLs."""

    allowed_writers: frozenset[str] = frozenset({"system"})
    max_content_length: int = 4000
    episodic_ttl_seconds: float | None = _EPISODIC_TTL_SECONDS
    procedural_ttl_seconds: float | None = _PROCEDURAL_TTL_SECONDS
    semantic_ttl_seconds: float | None = None
    delete_roles: frozenset[str] = frozenset({"admin"})

    def ttl_for(self, kind: MemoryKind) -> float | None:
        if kind == "episodic":
            return self.episodic_ttl_seconds
        if kind == "procedural":
            return self.procedural_ttl_seconds
        return self.semantic_ttl_seconds


class MemoryService:
    """Long-term memory writes come only from trusted graph writers (e.g. finalize)."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        auditor: AuditLogger | None = None,
        policy: MemoryWritePolicy | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._store = store
        self._auditor = auditor
        self._policy = policy if policy is not None else MemoryWritePolicy()
        self._clock = clock if clock is not None else _utc_now

    async def add(
        self,
        kind: MemoryKind,
        content: str,
        *,
        ref_id: str | None = None,
        writer: str = "system",
        expires_at: datetime | None = None,
        now: datetime | None = None,
        incident_id: str | None = None,
    ) -> MemoryRecord:
        if writer not in self._policy.allowed_writers:
            raise MemoryWriteDeniedError(f"writer {writer!r} is not allowed to write memory")
        cleaned = content.strip()
        if not cleaned:
            raise MemoryValidationError("memory content must not be empty")
        if len(cleaned) > self._policy.max_content_length:
            raise MemoryValidationError(
                f"memory content exceeds {self._policy.max_content_length} chars"
            )
        current = now if now is not None else self._clock()
        ttl_seconds = self._policy.ttl_for(kind)
        expiry = expires_at
        if expiry is None and ttl_seconds is not None:
            expiry = current + timedelta(seconds=ttl_seconds)
        memory_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"opspilot:memory:{kind}:{ref_id or ''}:{cleaned}",
            )
        )
        existing = await self._store.get(memory_id)
        if existing is not None:
            return existing
        record = MemoryRecord(
            id=memory_id,
            kind=kind,
            ref_id=ref_id,
            content=cleaned,
            expires_at=expiry,
            created_at=current,
        )
        stored = await self._store.add(record)
        try:
            await self._audit(
                action="memory.written",
                actor=writer,
                incident_id=incident_id,
                payload={
                    "memory_id": stored.id,
                    "kind": stored.kind,
                    "ref_id": stored.ref_id,
                },
                ts=current,
            )
        except AuditWriteError:
            await self._store.delete(stored.id)
            raise
        return stored

    async def remember_incident(
        self,
        state: IncidentState,
        report: RetrospectiveReport,
        *,
        writer: str = "system",
    ) -> list[MemoryRecord]:
        """Write episodic summary + procedural playbook candidate for successful runs."""
        now = report.generated_at
        incident_id = state.get("incident_id", report.incident_id)
        root_cause = report.root_cause if report.root_cause is not None else state.get("root_cause")
        plan = report.plan if report.plan is not None else state.get("plan")
        execution = report.execution if report.execution is not None else state.get("execution")
        verification = (
            report.verification
            if report.verification is not None
            else state.get("verification")
        )
        parts = [f"incident {incident_id} {report.status}"]
        if root_cause is not None:
            parts.append(f"root_cause={root_cause.statement}")
        if plan is not None:
            parts.append(f"action={plan.action_id}")
        if verification is not None:
            parts.append(f"verification={verification.status}")
        written = [
            await self.add(
                "episodic",
                "; ".join(parts),
                ref_id=incident_id,
                writer=writer,
                now=now,
                incident_id=incident_id,
            )
        ]
        if (
            report.status == "done"
            and plan is not None
            and execution is not None
            and execution.status == "succeeded"
            and verification is not None
            and verification.status == "recovered"
        ):
            service = plan.params.get("service", "")
            params = ",".join(f"{key}={value}" for key, value in sorted(plan.params.items()))
            statement = root_cause.statement if root_cause is not None else "unknown"
            content = (
                f"[playbook-candidate] service={service} action={plan.action_id} "
                f"params={params} root_cause={statement}"
            )
            written.append(
                await self.add(
                    "procedural",
                    content,
                    ref_id=plan.action_id,
                    writer=writer,
                    now=now,
                    incident_id=incident_id,
                )
            )
        return written

    async def retrieve(
        self,
        query: str = "",
        *,
        kind: MemoryKind | None = None,
        ref_id: str | None = None,
        limit: int = 20,
        now: datetime | None = None,
    ) -> list[MemoryRecord]:
        current = now if now is not None else self._clock()
        return await self._store.search(
            query,
            kind=kind,
            ref_id=ref_id,
            now=current,
            limit=limit,
        )

    async def delete(self, memory_id: str, *, actor: str, role: str) -> MemoryRecord:
        if role not in self._policy.delete_roles:
            raise MemoryPermissionError(f"role {role!r} cannot delete memory")
        deleted = await self._store.delete(memory_id)
        if deleted is None:
            raise MemoryNotFoundError(f"memory {memory_id} not found")
        try:
            await self._audit(
                action="memory.deleted",
                actor=actor,
                incident_id=None,
                payload={
                    "memory_id": deleted.id,
                    "kind": deleted.kind,
                    "ref_id": deleted.ref_id,
                },
                ts=self._clock(),
            )
        except AuditWriteError:
            await self._store.add(deleted)
            raise
        return deleted

    async def _audit(
        self,
        *,
        action: str,
        actor: str,
        incident_id: str | None,
        payload: dict[str, object],
        ts: datetime,
    ) -> None:
        if self._auditor is None:
            return
        await self._auditor.log(
            action=action,
            actor=actor,
            incident_id=incident_id,
            payload=payload,
            ts=ts,
        )


def default_memory_service(
    settings: Settings | None = None,
    *,
    auditor: AuditLogger | None = None,
) -> MemoryService:
    """Production memory service backed by domain.memory."""
    cfg = settings if settings is not None else get_settings()
    return MemoryService(
        PostgresMemoryStore(AsyncpgSqlExecutor(cfg.database_url)),
        auditor=auditor,
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "MemoryNotFoundError",
    "MemoryPermissionError",
    "MemoryService",
    "MemoryServiceError",
    "MemoryValidationError",
    "MemoryWriteDeniedError",
    "MemoryWritePolicy",
    "default_memory_service",
]
