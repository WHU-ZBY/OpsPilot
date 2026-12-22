"""Append-only audit_log repository (design 06 §6.12; FR-10)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel

AuditOrder = Literal["asc", "desc"]


class AuditEvent(BaseModel):
    id: int | None = None
    incident_id: str | None = None
    thread_id: str | None = None
    actor: str
    action: str
    payload: dict[str, object] | None = None
    ts: datetime


class AuditStore(Protocol):
    async def append(self, event: AuditEvent) -> AuditEvent: ...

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
    ) -> list[AuditEvent]: ...


class InMemoryAuditStore:
    """Append-only in-memory audit log for tests and local runs."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    async def append(self, event: AuditEvent) -> AuditEvent:
        stored = event.model_copy(update={"id": len(self._events) + 1})
        self._events.append(stored)
        return stored.model_copy(deep=True)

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
        events = [
            event
            for event in self._events
            if (incident_id is None or event.incident_id == incident_id)
            and (actor is None or event.actor == actor)
            and (action is None or event.action == action)
            and (start is None or event.ts >= start)
            and (end is None or event.ts <= end)
        ]
        if order == "desc":
            events.reverse()
        return [event.model_copy(deep=True) for event in events[:limit]]


AUDIT_DDL: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS domain",
    """
    CREATE TABLE IF NOT EXISTS domain.audit_log (
        id BIGSERIAL PRIMARY KEY,
        incident_id UUID,
        thread_id VARCHAR(64),
        actor VARCHAR(128) NOT NULL,
        action VARCHAR(64) NOT NULL,
        payload JSONB,
        ts TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_log_incident_ts "
    "ON domain.audit_log (incident_id, ts)",
    "CREATE INDEX IF NOT EXISTS idx_audit_log_actor_ts "
    "ON domain.audit_log (actor, ts)",
    """
    CREATE OR REPLACE FUNCTION domain.reject_audit_mutation() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'audit_log is append-only' USING ERRCODE = '55000';
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    CREATE OR REPLACE TRIGGER audit_log_append_only
    BEFORE UPDATE OR DELETE ON domain.audit_log
    FOR EACH ROW EXECUTE FUNCTION domain.reject_audit_mutation()
    """,
    """
    CREATE OR REPLACE TRIGGER audit_log_no_truncate
    BEFORE TRUNCATE ON domain.audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION domain.reject_audit_mutation()
    """,
)

_COLUMNS = (
    "id, incident_id::text AS incident_id, thread_id, actor, action, payload, ts"
)


class AuditSqlExecutor(Protocol):
    async def fetch(
        self, sql: str, params: Mapping[str, object]
    ) -> list[Mapping[str, object]]: ...

    async def execute(
        self, sql: str, params: Mapping[str, object] | None = None
    ) -> None: ...


async def ensure_audit_schema(executor: AuditSqlExecutor) -> None:
    """Create the audit_log table, indexes and append-only trigger (idempotent)."""
    for statement in AUDIT_DDL:
        await executor.execute(statement)


class PostgresAuditStore:
    """Postgres audit_log store; UPDATE/DELETE are rejected by a DB trigger."""

    def __init__(self, executor: AuditSqlExecutor) -> None:
        self._executor = executor

    async def append(self, event: AuditEvent) -> AuditEvent:
        sql = (
            "INSERT INTO domain.audit_log "
            "(incident_id, thread_id, actor, action, payload, ts) "
            "VALUES (CAST(:incident_id AS uuid), :thread_id, :actor, :action, "
            "CAST(:payload AS jsonb), :ts) "
            f"RETURNING {_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "incident_id": event.incident_id,
                "thread_id": event.thread_id,
                "actor": event.actor,
                "action": event.action,
                "payload": (
                    json.dumps(event.payload, ensure_ascii=False)
                    if event.payload is not None
                    else None
                ),
                "ts": event.ts,
            },
        )
        return _row_to_event(rows[0])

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
        clauses: list[str] = []
        params: dict[str, object] = {"limit": limit}
        if incident_id is not None:
            clauses.append("incident_id = CAST(:incident_id AS uuid)")
            params["incident_id"] = incident_id
        if actor is not None:
            clauses.append("actor = :actor")
            params["actor"] = actor
        if action is not None:
            clauses.append("action = :action")
            params["action"] = action
        if start is not None:
            clauses.append("ts >= :start")
            params["start"] = start
        if end is not None:
            clauses.append("ts <= :end")
            params["end"] = end
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        direction = "DESC" if order == "desc" else "ASC"
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.audit_log {where}"
            f"ORDER BY id {direction} LIMIT :limit",
            params,
        )
        return [_row_to_event(row) for row in rows]


def _row_to_event(row: Mapping[str, object]) -> AuditEvent:
    raw_payload = row.get("payload")
    if isinstance(raw_payload, str):
        payload: dict[str, object] | None = json.loads(raw_payload)
    elif isinstance(raw_payload, Mapping):
        payload = {str(key): value for key, value in raw_payload.items()}
    else:
        payload = None
    return AuditEvent.model_validate(
        {
            "id": row["id"],
            "incident_id": row["incident_id"],
            "thread_id": row["thread_id"],
            "actor": row["actor"],
            "action": row["action"],
            "payload": payload,
            "ts": row["ts"],
        }
    )


__all__ = [
    "AUDIT_DDL",
    "AuditEvent",
    "AuditOrder",
    "AuditSqlExecutor",
    "AuditStore",
    "InMemoryAuditStore",
    "PostgresAuditStore",
    "ensure_audit_schema",
]
