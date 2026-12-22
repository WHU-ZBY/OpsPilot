"""Approvals repository: domain schema DDL, in-memory and Postgres stores (design 06 §6.8)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel

ApprovalStatus = Literal[
    "pending",
    "approved",
    "edited",
    "rejected",
    "escalated",
    "expired",
]
ApprovalDecisionKind = Literal["approve", "edit", "reject"]
ApprovalRiskLevel = Literal["L1", "L2"]


class ApprovalRecord(BaseModel):
    """A row of ``domain.approvals`` (design 06 §6.8; interface 00 §7.2)."""

    id: str
    incident_id: str
    plan_id: str
    status: ApprovalStatus = "pending"
    risk_level: ApprovalRiskLevel
    version: int = 0
    decided_by: str | None = None
    decision: ApprovalDecisionKind | None = None
    decision_payload: dict[str, object] | None = None
    sla_deadline: datetime
    next_check_at: datetime
    created_at: datetime
    decided_at: datetime | None = None


class ApprovalStore(Protocol):
    async def create(self, record: ApprovalRecord) -> ApprovalRecord: ...

    async def get(self, approval_id: str) -> ApprovalRecord | None: ...

    async def find_pending(self, incident_id: str, plan_id: str) -> ApprovalRecord | None: ...

    async def decide(
        self,
        approval_id: str,
        *,
        expected_version: int,
        status: ApprovalStatus,
        decision: ApprovalDecisionKind,
        decided_by: str,
        decision_payload: dict[str, object] | None,
        decided_at: datetime,
    ) -> ApprovalRecord | None: ...

    async def upgrade_risk(
        self,
        approval_id: str,
        *,
        expected_version: int,
        risk_level: ApprovalRiskLevel,
        sla_deadline: datetime,
        next_check_at: datetime,
    ) -> ApprovalRecord | None: ...

    async def expire(
        self,
        approval_id: str,
        *,
        expected_version: int,
        decided_by: str,
        decided_at: datetime,
    ) -> ApprovalRecord | None: ...

    async def list_due(self, now: datetime, *, limit: int = 100) -> list[ApprovalRecord]: ...

    async def list_all(self) -> list[ApprovalRecord]: ...


class InMemoryApprovalStore:
    """Deterministic approval store mirroring the Postgres conditional-update semantics."""

    def __init__(self) -> None:
        self._records: dict[str, ApprovalRecord] = {}

    async def create(self, record: ApprovalRecord) -> ApprovalRecord:
        if record.id in self._records:
            raise ValueError(f"approval {record.id} already exists")
        if record.status == "pending" and any(
            existing.status == "pending"
            and existing.incident_id == record.incident_id
            and existing.plan_id == record.plan_id
            for existing in self._records.values()
        ):
            raise ValueError("pending approval already exists for incident/plan")
        self._records[record.id] = record.model_copy(deep=True)
        return record.model_copy(deep=True)

    async def get(self, approval_id: str) -> ApprovalRecord | None:
        record = self._records.get(approval_id)
        return record.model_copy(deep=True) if record is not None else None

    async def find_pending(self, incident_id: str, plan_id: str) -> ApprovalRecord | None:
        matches = [
            record
            for record in self._records.values()
            if record.status == "pending"
            and record.incident_id == incident_id
            and record.plan_id == plan_id
        ]
        if not matches:
            return None
        latest = max(matches, key=lambda record: (record.created_at, record.id))
        return latest.model_copy(deep=True)

    async def decide(
        self,
        approval_id: str,
        *,
        expected_version: int,
        status: ApprovalStatus,
        decision: ApprovalDecisionKind,
        decided_by: str,
        decision_payload: dict[str, object] | None,
        decided_at: datetime,
    ) -> ApprovalRecord | None:
        record = self._records.get(approval_id)
        if (
            record is None
            or record.status != "pending"
            or record.version != expected_version
        ):
            return None
        updated = record.model_copy(
            update={
                "status": status,
                "version": record.version + 1,
                "decision": decision,
                "decided_by": decided_by,
                "decision_payload": decision_payload,
                "decided_at": decided_at,
            }
        )
        self._records[approval_id] = updated
        return updated.model_copy(deep=True)

    async def upgrade_risk(
        self,
        approval_id: str,
        *,
        expected_version: int,
        risk_level: ApprovalRiskLevel,
        sla_deadline: datetime,
        next_check_at: datetime,
    ) -> ApprovalRecord | None:
        record = self._records.get(approval_id)
        if (
            record is None
            or record.status != "pending"
            or record.version != expected_version
            or record.risk_level != "L1"
        ):
            return None
        updated = record.model_copy(
            update={
                "risk_level": risk_level,
                "sla_deadline": sla_deadline,
                "next_check_at": next_check_at,
                "version": record.version + 1,
            }
        )
        self._records[approval_id] = updated
        return updated.model_copy(deep=True)

    async def expire(
        self,
        approval_id: str,
        *,
        expected_version: int,
        decided_by: str,
        decided_at: datetime,
    ) -> ApprovalRecord | None:
        record = self._records.get(approval_id)
        if (
            record is None
            or record.status != "pending"
            or record.version != expected_version
        ):
            return None
        updated = record.model_copy(
            update={
                "status": "expired",
                "version": record.version + 1,
                "decided_by": decided_by,
                "decided_at": decided_at,
            }
        )
        self._records[approval_id] = updated
        return updated.model_copy(deep=True)

    async def list_due(self, now: datetime, *, limit: int = 100) -> list[ApprovalRecord]:
        due = [
            record
            for record in self._records.values()
            if record.status == "pending" and record.next_check_at <= now
        ]
        due.sort(key=lambda record: (record.next_check_at, record.id))
        return [record.model_copy(deep=True) for record in due[:limit]]

    async def list_all(self) -> list[ApprovalRecord]:
        records = list(self._records.values())
        records.sort(key=lambda record: (record.created_at, record.id))
        return [record.model_copy(deep=True) for record in records]


APPROVALS_DDL: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS domain",
    """
    CREATE TABLE IF NOT EXISTS domain.approvals (
        id UUID PRIMARY KEY,
        incident_id UUID NOT NULL,
        plan_id UUID NOT NULL,
        status VARCHAR(16) NOT NULL,
        risk_level VARCHAR(4) NOT NULL,
        version INTEGER NOT NULL DEFAULT 0,
        decided_by VARCHAR(128),
        decision VARCHAR(16),
        decision_payload JSONB,
        sla_deadline TIMESTAMPTZ NOT NULL,
        next_check_at TIMESTAMPTZ NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        decided_at TIMESTAMPTZ
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_approvals_next_check_at_pending "
    "ON domain.approvals (next_check_at) WHERE status = 'pending'",
    "CREATE INDEX IF NOT EXISTS idx_approvals_incident_id ON domain.approvals (incident_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_approvals_pending_plan "
    "ON domain.approvals (incident_id, plan_id) WHERE status = 'pending'",
)

_COLUMNS = (
    "id::text AS id, incident_id::text AS incident_id, plan_id::text AS plan_id, "
    "status, risk_level, version, decided_by, decision, decision_payload, "
    "sla_deadline, next_check_at, created_at, decided_at"
)


class ApprovalSqlExecutor(Protocol):
    async def fetch(
        self, sql: str, params: Mapping[str, object]
    ) -> list[Mapping[str, object]]: ...

    async def execute(
        self, sql: str, params: Mapping[str, object] | None = None
    ) -> None: ...


async def ensure_approvals_schema(executor: ApprovalSqlExecutor) -> None:
    """Create the domain schema and approvals table/indexes (idempotent)."""
    for statement in APPROVALS_DDL:
        await executor.execute(statement)


class PostgresApprovalStore:
    """Postgres approvals store using ``UPDATE ... WHERE status/version`` optimistic locking."""

    def __init__(self, executor: ApprovalSqlExecutor) -> None:
        self._executor = executor

    async def create(self, record: ApprovalRecord) -> ApprovalRecord:
        sql = (
            "INSERT INTO domain.approvals ("
            "id, incident_id, plan_id, status, risk_level, version, decided_by, "
            "decision, decision_payload, sla_deadline, next_check_at, created_at, decided_at"
            ") VALUES ("
            "CAST(:id AS uuid), CAST(:incident_id AS uuid), CAST(:plan_id AS uuid), "
            ":status, :risk_level, :version, :decided_by, :decision, "
            "CAST(:decision_payload AS jsonb), :sla_deadline, :next_check_at, "
            ":created_at, :decided_at"
            ") ON CONFLICT (incident_id, plan_id) WHERE status = 'pending' DO NOTHING "
            f"RETURNING {_COLUMNS}"
        )
        rows = await self._executor.fetch(sql, _params_for(record))
        if rows:
            return _row_to_record(rows[0])
        existing = await self.find_pending(record.incident_id, record.plan_id)
        if existing is not None:
            return existing
        raise RuntimeError(f"failed to create approval {record.id}")

    async def get(self, approval_id: str) -> ApprovalRecord | None:
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.approvals WHERE id = CAST(:id AS uuid)",
            {"id": approval_id},
        )
        return _row_to_record(rows[0]) if rows else None

    async def find_pending(self, incident_id: str, plan_id: str) -> ApprovalRecord | None:
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.approvals "
            "WHERE incident_id = CAST(:incident_id AS uuid) "
            "AND plan_id = CAST(:plan_id AS uuid) AND status = 'pending' "
            "ORDER BY created_at DESC, id LIMIT 1",
            {"incident_id": incident_id, "plan_id": plan_id},
        )
        return _row_to_record(rows[0]) if rows else None

    async def decide(
        self,
        approval_id: str,
        *,
        expected_version: int,
        status: ApprovalStatus,
        decision: ApprovalDecisionKind,
        decided_by: str,
        decision_payload: dict[str, object] | None,
        decided_at: datetime,
    ) -> ApprovalRecord | None:
        sql = (
            "UPDATE domain.approvals SET status = :status, version = version + 1, "
            "decided_by = :decided_by, decision = :decision, "
            "decision_payload = CAST(:decision_payload AS jsonb), decided_at = :decided_at "
            "WHERE id = CAST(:id AS uuid) AND status = 'pending' "
            f"AND version = :expected_version RETURNING {_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "id": approval_id,
                "expected_version": expected_version,
                "status": status,
                "decision": decision,
                "decided_by": decided_by,
                "decision_payload": _dump_payload(decision_payload),
                "decided_at": decided_at,
            },
        )
        return _row_to_record(rows[0]) if rows else None

    async def upgrade_risk(
        self,
        approval_id: str,
        *,
        expected_version: int,
        risk_level: ApprovalRiskLevel,
        sla_deadline: datetime,
        next_check_at: datetime,
    ) -> ApprovalRecord | None:
        sql = (
            "UPDATE domain.approvals SET risk_level = :risk_level, "
            "version = version + 1, sla_deadline = :sla_deadline, "
            "next_check_at = :next_check_at "
            "WHERE id = CAST(:id AS uuid) AND status = 'pending' "
            "AND version = :expected_version AND risk_level = 'L1' "
            f"RETURNING {_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "id": approval_id,
                "expected_version": expected_version,
                "risk_level": risk_level,
                "sla_deadline": sla_deadline,
                "next_check_at": next_check_at,
            },
        )
        return _row_to_record(rows[0]) if rows else None

    async def expire(
        self,
        approval_id: str,
        *,
        expected_version: int,
        decided_by: str,
        decided_at: datetime,
    ) -> ApprovalRecord | None:
        sql = (
            "UPDATE domain.approvals SET status = 'expired', version = version + 1, "
            "decided_by = :decided_by, decided_at = :decided_at "
            "WHERE id = CAST(:id AS uuid) AND status = 'pending' "
            f"AND version = :expected_version RETURNING {_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "id": approval_id,
                "expected_version": expected_version,
                "decided_by": decided_by,
                "decided_at": decided_at,
            },
        )
        return _row_to_record(rows[0]) if rows else None

    async def list_due(self, now: datetime, *, limit: int = 100) -> list[ApprovalRecord]:
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.approvals "
            "WHERE status = 'pending' AND next_check_at <= :now "
            "ORDER BY next_check_at, id LIMIT :limit",
            {"now": now, "limit": limit},
        )
        return [_row_to_record(row) for row in rows]

    async def list_all(self) -> list[ApprovalRecord]:
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.approvals "
            "ORDER BY created_at DESC, id DESC",
            {},
        )
        return [_row_to_record(row) for row in rows]


def _params_for(record: ApprovalRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "incident_id": record.incident_id,
        "plan_id": record.plan_id,
        "status": record.status,
        "risk_level": record.risk_level,
        "version": record.version,
        "decided_by": record.decided_by,
        "decision": record.decision,
        "decision_payload": _dump_payload(record.decision_payload),
        "sla_deadline": record.sla_deadline,
        "next_check_at": record.next_check_at,
        "created_at": record.created_at,
        "decided_at": record.decided_at,
    }


def _dump_payload(payload: dict[str, object] | None) -> str | None:
    if payload is None:
        return None
    return json.dumps(payload, ensure_ascii=False)


def _row_to_record(row: Mapping[str, object]) -> ApprovalRecord:
    raw_payload = row.get("decision_payload")
    if isinstance(raw_payload, str):
        payload: dict[str, object] | None = json.loads(raw_payload)
    elif isinstance(raw_payload, Mapping):
        payload = {str(key): value for key, value in raw_payload.items()}
    else:
        payload = None
    return ApprovalRecord.model_validate(
        {
            "id": str(row["id"]),
            "incident_id": str(row["incident_id"]),
            "plan_id": str(row["plan_id"]),
            "status": row["status"],
            "risk_level": row["risk_level"],
            "version": row["version"],
            "decided_by": row["decided_by"],
            "decision": row["decision"],
            "decision_payload": payload,
            "sla_deadline": row["sla_deadline"],
            "next_check_at": row["next_check_at"],
            "created_at": row["created_at"],
            "decided_at": row["decided_at"],
        }
    )


__all__ = [
    "APPROVALS_DDL",
    "ApprovalDecisionKind",
    "ApprovalRecord",
    "ApprovalRiskLevel",
    "ApprovalSqlExecutor",
    "ApprovalStatus",
    "ApprovalStore",
    "InMemoryApprovalStore",
    "PostgresApprovalStore",
    "ensure_approvals_schema",
]
