"""Auditor: append-only audit trail, audit sinks and fail-closed write error."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

import structlog

from opspilot.settings import Settings, get_settings
from opspilot.storage.audit import (
    AuditEvent,
    AuditOrder,
    AuditStore,
    PostgresAuditStore,
)
from opspilot.storage.sql import AsyncpgSqlExecutor

logger = structlog.get_logger(__name__)


class AuditWriteError(Exception):
    """Audit persistence failed; high-risk write paths fail closed (ERR_AUDIT)."""

    code = "ERR_AUDIT"


@dataclass(frozen=True)
class AuditEntry:
    action: str
    actor: str
    incident_id: str | None = None
    thread_id: str | None = None
    payload: dict[str, object] = field(default_factory=dict)
    ts: datetime = field(default_factory=lambda: datetime.now(UTC))


class AuditSink(Protocol):
    async def record(self, entry: AuditEntry) -> None: ...


class AuditLogger(Protocol):
    async def log(
        self,
        *,
        action: str,
        actor: str = "system",
        incident_id: str | None = None,
        thread_id: str | None = None,
        payload: dict[str, object] | None = None,
        ts: datetime | None = None,
    ) -> AuditEvent: ...


class InMemoryAuditSink:
    """Deterministic audit sink for tests and local runs."""

    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class LoggingAuditSink:
    """Structured-log audit sink used when no persistent audit store is configured."""

    async def record(self, entry: AuditEntry) -> None:
        logger.info(
            "audit",
            action=entry.action,
            actor=entry.actor,
            incident_id=entry.incident_id,
            thread_id=entry.thread_id,
            payload=entry.payload,
            ts=entry.ts.isoformat(),
        )


class Auditor:
    """Writes audit events to the append-only store and exposes filtered queries."""

    def __init__(
        self,
        store: AuditStore,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._clock = clock if clock is not None else _utc_now

    @property
    def store(self) -> AuditStore:
        return self._store

    async def log(
        self,
        *,
        action: str,
        actor: str = "system",
        incident_id: str | None = None,
        thread_id: str | None = None,
        payload: dict[str, object] | None = None,
        ts: datetime | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            incident_id=incident_id,
            thread_id=thread_id,
            actor=actor,
            action=action,
            payload=dict(payload) if payload is not None else None,
            ts=ts if ts is not None else self._clock(),
        )
        try:
            return await self._store.append(event)
        except AuditWriteError:
            raise
        except Exception as exc:
            raise AuditWriteError(f"audit write failed: {exc}") from exc

    async def record(self, entry: AuditEntry) -> None:
        await self.log(
            action=entry.action,
            actor=entry.actor,
            incident_id=entry.incident_id,
            thread_id=entry.thread_id,
            payload=entry.payload,
            ts=entry.ts,
        )

    async def query(
        self,
        *,
        incident_id: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 100,
        order: AuditOrder = "asc",
    ) -> list[AuditEvent]:
        return await self._store.query(
            incident_id=incident_id,
            actor=actor,
            action=action,
            start=start,
            end=end,
            limit=limit,
            order=order,
        )


def default_auditor(settings: Settings | None = None) -> Auditor:
    """Production auditor backed by domain.audit_log."""
    cfg = settings if settings is not None else get_settings()
    return Auditor(PostgresAuditStore(AsyncpgSqlExecutor(cfg.database_url)))


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "AuditEntry",
    "AuditLogger",
    "AuditSink",
    "AuditWriteError",
    "Auditor",
    "InMemoryAuditSink",
    "LoggingAuditSink",
    "default_auditor",
]
