"""Execution records store: idempotency keys on domain.action_executions (design 06 §6.7)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, Field

ExecutionRecordStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "failed",
    "rolled_back",
]


class ExecutionRecord(BaseModel):
    """A row of ``domain.action_executions`` (design 06 §6.7; interface 00 §7.2)."""

    id: str
    plan_id: str
    incident_id: str
    idempotency_key: str
    attempt: int
    action_id: str
    status: ExecutionRecordStatus
    result: dict[str, object] = Field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ExecutionStore(Protocol):
    async def get(self, idempotency_key: str) -> ExecutionRecord | None: ...

    async def list_all(self, incident_id: str | None = None) -> list[ExecutionRecord]: ...

    async def claim(self, record: ExecutionRecord) -> bool: ...

    async def finish(
        self,
        idempotency_key: str,
        *,
        status: ExecutionRecordStatus,
        result: dict[str, object],
        finished_at: datetime,
    ) -> ExecutionRecord | None: ...


class InMemoryExecutionStore:
    """Deterministic executed_store with atomic claim semantics."""

    def __init__(self) -> None:
        self._records: dict[str, ExecutionRecord] = {}

    async def get(self, idempotency_key: str) -> ExecutionRecord | None:
        record = self._records.get(idempotency_key)
        return record.model_copy(deep=True) if record is not None else None

    async def list_all(self, incident_id: str | None = None) -> list[ExecutionRecord]:
        records = [
            record
            for record in self._records.values()
            if incident_id is None or record.incident_id == incident_id
        ]
        records.sort(key=lambda record: (record.started_at or datetime.min, record.id))
        return [record.model_copy(deep=True) for record in records]

    async def claim(self, record: ExecutionRecord) -> bool:
        if record.idempotency_key in self._records:
            return False
        self._records[record.idempotency_key] = record.model_copy(deep=True)
        return True

    async def finish(
        self,
        idempotency_key: str,
        *,
        status: ExecutionRecordStatus,
        result: dict[str, object],
        finished_at: datetime,
    ) -> ExecutionRecord | None:
        record = self._records.get(idempotency_key)
        if record is None:
            return None
        updated = record.model_copy(
            update={"status": status, "result": result, "finished_at": finished_at}
        )
        self._records[idempotency_key] = updated
        return updated.model_copy(deep=True)


EXECUTIONS_DDL: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS domain",
    """
    CREATE TABLE IF NOT EXISTS domain.action_executions (
        id UUID PRIMARY KEY,
        plan_id UUID NOT NULL,
        incident_id UUID NOT NULL,
        idempotency_key VARCHAR(128) NOT NULL UNIQUE,
        attempt INTEGER NOT NULL,
        action_id VARCHAR(64) NOT NULL,
        status VARCHAR(16) NOT NULL,
        result JSONB,
        started_at TIMESTAMPTZ,
        finished_at TIMESTAMPTZ
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_action_executions_incident_id "
    "ON domain.action_executions (incident_id)",
    "CREATE INDEX IF NOT EXISTS idx_action_executions_plan_id "
    "ON domain.action_executions (plan_id)",
)

_COLUMNS = (
    "id::text AS id, plan_id::text AS plan_id, incident_id::text AS incident_id, "
    "idempotency_key, attempt, action_id, status, result, started_at, finished_at"
)


class ExecutionSqlExecutor(Protocol):
    async def fetch(
        self, sql: str, params: Mapping[str, object]
    ) -> list[Mapping[str, object]]: ...

    async def execute(
        self, sql: str, params: Mapping[str, object] | None = None
    ) -> None: ...


async def ensure_executions_schema(executor: ExecutionSqlExecutor) -> None:
    """Create the domain schema and action_executions table/indexes (idempotent)."""
    for statement in EXECUTIONS_DDL:
        await executor.execute(statement)


class PostgresExecutionStore:
    """Postgres executed_store; UNIQUE(idempotency_key) + ON CONFLICT is the DB backstop."""

    def __init__(self, executor: ExecutionSqlExecutor) -> None:
        self._executor = executor

    async def get(self, idempotency_key: str) -> ExecutionRecord | None:
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.action_executions "
            "WHERE idempotency_key = :idempotency_key",
            {"idempotency_key": idempotency_key},
        )
        return _row_to_record(rows[0]) if rows else None

    async def list_all(self, incident_id: str | None = None) -> list[ExecutionRecord]:
        if incident_id is None:
            rows = await self._executor.fetch(
                f"SELECT {_COLUMNS} FROM domain.action_executions "
                "ORDER BY started_at NULLS LAST, id",
                {},
            )
        else:
            rows = await self._executor.fetch(
                f"SELECT {_COLUMNS} FROM domain.action_executions "
                "WHERE incident_id = CAST(:incident_id AS uuid) "
                "ORDER BY started_at NULLS LAST, id",
                {"incident_id": incident_id},
            )
        return [_row_to_record(row) for row in rows]

    async def claim(self, record: ExecutionRecord) -> bool:
        sql = (
            "INSERT INTO domain.action_executions ("
            "id, plan_id, incident_id, idempotency_key, attempt, action_id, "
            "status, result, started_at, finished_at"
            ") VALUES ("
            "CAST(:id AS uuid), CAST(:plan_id AS uuid), CAST(:incident_id AS uuid), "
            ":idempotency_key, :attempt, :action_id, :status, "
            "CAST(:result AS jsonb), :started_at, :finished_at"
            ") ON CONFLICT (idempotency_key) DO NOTHING RETURNING id::text AS id"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "id": record.id,
                "plan_id": record.plan_id,
                "incident_id": record.incident_id,
                "idempotency_key": record.idempotency_key,
                "attempt": record.attempt,
                "action_id": record.action_id,
                "status": record.status,
                "result": json.dumps(record.result, ensure_ascii=False),
                "started_at": record.started_at,
                "finished_at": record.finished_at,
            },
        )
        return bool(rows)

    async def finish(
        self,
        idempotency_key: str,
        *,
        status: ExecutionRecordStatus,
        result: dict[str, object],
        finished_at: datetime,
    ) -> ExecutionRecord | None:
        sql = (
            "UPDATE domain.action_executions SET status = :status, "
            "result = CAST(:result AS jsonb), finished_at = :finished_at "
            "WHERE idempotency_key = :idempotency_key "
            f"RETURNING {_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "idempotency_key": idempotency_key,
                "status": status,
                "result": json.dumps(result, ensure_ascii=False),
                "finished_at": finished_at,
            },
        )
        return _row_to_record(rows[0]) if rows else None


def _row_to_record(row: Mapping[str, object]) -> ExecutionRecord:
    raw_result = row.get("result")
    if isinstance(raw_result, str):
        result: dict[str, object] = json.loads(raw_result)
    elif isinstance(raw_result, Mapping):
        result = {str(key): value for key, value in raw_result.items()}
    else:
        result = {}
    return ExecutionRecord.model_validate(
        {
            "id": str(row["id"]),
            "plan_id": str(row["plan_id"]),
            "incident_id": str(row["incident_id"]),
            "idempotency_key": row["idempotency_key"],
            "attempt": row["attempt"],
            "action_id": row["action_id"],
            "status": row["status"],
            "result": result,
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }
    )


__all__ = [
    "EXECUTIONS_DDL",
    "ExecutionRecord",
    "ExecutionRecordStatus",
    "ExecutionSqlExecutor",
    "ExecutionStore",
    "InMemoryExecutionStore",
    "PostgresExecutionStore",
    "ensure_executions_schema",
]
