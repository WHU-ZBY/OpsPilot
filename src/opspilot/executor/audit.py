"""Append-only audit sink contract used by the executor and rollback paths."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class AuditEntry:
    action: str
    actor: str
    incident_id: str | None
    payload: dict[str, Any] = field(default_factory=dict)
    ts: datetime = field(default_factory=lambda: datetime.now(UTC))


class AuditSink(Protocol):
    def record(self, entry: AuditEntry) -> None: ...


class InMemoryAuditSink:
    """Deterministic audit sink for tests and local runs."""

    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class LoggingAuditSink:
    """Default production audit fallback until the append-only audit_log lands."""

    def record(self, entry: AuditEntry) -> None:
        logger.info(
            "audit",
            action=entry.action,
            actor=entry.actor,
            incident_id=entry.incident_id,
            payload=entry.payload,
            ts=entry.ts.isoformat(),
        )


__all__ = ["AuditEntry", "AuditSink", "InMemoryAuditSink", "LoggingAuditSink"]
