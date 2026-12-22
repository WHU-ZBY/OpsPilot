"""Alerts/incidents store and DDL (design 06 §6.2-6.3, §10)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from opspilot.ingest.aggregation import IncidentProfile, tokens_for
from opspilot.models import (
    AlertRecord,
    AlertRecordStatus,
    IncidentRow,
    RiskLevel,
    Severity,
)

TERMINAL_INCIDENT_STATUSES: frozenset[str] = frozenset({"done", "escalated", "failed"})
_SEVERITY_RANK: dict[str, int] = {"info": 0, "warning": 1, "critical": 2}


def _higher_severity(left: Severity | None, right: Severity) -> Severity:
    if left is None:
        return right
    if _SEVERITY_RANK[right] >= _SEVERITY_RANK[left]:
        return right
    return left


class IngestStore(Protocol):
    async def get_alert(self, fingerprint: str) -> AlertRecord | None: ...

    async def get_alert_by_id(self, alert_id: int) -> AlertRecord | None: ...

    async def list_alerts(self) -> list[AlertRecord]: ...

    async def create_alert(self, record: AlertRecord) -> AlertRecord | None: ...

    async def merge_alert(
        self,
        fingerprint: str,
        *,
        last_seen: datetime,
        status: AlertRecordStatus,
    ) -> AlertRecord | None: ...

    async def assign_alert_incident(
        self, fingerprint: str, incident_id: str
    ) -> AlertRecord | None: ...

    async def create_incident(self, record: IncidentRow) -> IncidentRow: ...

    async def get_incident(self, incident_id: str) -> IncidentRow | None: ...

    async def list_incidents(self) -> list[IncidentRow]: ...

    async def set_alert_status(
        self, alert_id: int, *, status: AlertRecordStatus
    ) -> AlertRecord | None: ...

    async def suppress_alert(
        self, alert_id: int, *, until: datetime, reason: str
    ) -> AlertRecord | None: ...

    async def assign_incident_by_alert_id(
        self, alert_id: int, incident_id: str
    ) -> AlertRecord | None: ...

    async def touch_incident(
        self,
        incident_id: str,
        *,
        severity: Severity,
        updated_at: datetime,
    ) -> IncidentRow | None: ...

    async def update_incident_status(
        self,
        incident_id: str,
        *,
        status: str,
        updated_at: datetime,
    ) -> IncidentRow | None: ...

    async def list_open_incident_profiles(self) -> list[IncidentProfile]: ...


class InMemoryIngestStore:
    """Deterministic alerts/incidents store mirroring the Postgres unique/update semantics."""

    def __init__(self) -> None:
        self._alerts: dict[str, AlertRecord] = {}
        self._incidents: dict[str, IncidentRow] = {}
        self._next_alert_id = 1

    async def get_alert(self, fingerprint: str) -> AlertRecord | None:
        record = self._alerts.get(fingerprint)
        return record.model_copy(deep=True) if record is not None else None

    async def get_alert_by_id(self, alert_id: int) -> AlertRecord | None:
        for record in self._alerts.values():
            if record.id == alert_id:
                return record.model_copy(deep=True)
        return None

    async def list_alerts(self) -> list[AlertRecord]:
        return [record.model_copy(deep=True) for record in self._alerts.values()]

    async def create_alert(self, record: AlertRecord) -> AlertRecord | None:
        if record.fingerprint in self._alerts:
            return None
        alert_id = record.id if record.id is not None else self._next_alert_id
        self._next_alert_id = max(self._next_alert_id, alert_id + 1)
        stored = record.model_copy(update={"id": alert_id}, deep=True)
        self._alerts[record.fingerprint] = stored
        return stored.model_copy(deep=True)

    async def merge_alert(
        self,
        fingerprint: str,
        *,
        last_seen: datetime,
        status: AlertRecordStatus,
    ) -> AlertRecord | None:
        record = self._alerts.get(fingerprint)
        if record is None:
            return None
        updated = record.model_copy(
            update={
                "count": record.count + 1,
                "last_seen": max(record.last_seen, last_seen),
                "status": status,
            }
        )
        self._alerts[fingerprint] = updated
        return updated.model_copy(deep=True)

    async def assign_alert_incident(
        self, fingerprint: str, incident_id: str
    ) -> AlertRecord | None:
        record = self._alerts.get(fingerprint)
        if record is None:
            return None
        updated = record.model_copy(update={"incident_id": incident_id})
        self._alerts[fingerprint] = updated
        return updated.model_copy(deep=True)

    async def create_incident(self, record: IncidentRow) -> IncidentRow:
        if record.id in self._incidents or any(
            existing.thread_id == record.thread_id for existing in self._incidents.values()
        ):
            raise ValueError(f"incident {record.id} already exists")
        stored = record.model_copy(deep=True)
        self._incidents[record.id] = stored
        return stored.model_copy(deep=True)

    async def get_incident(self, incident_id: str) -> IncidentRow | None:
        record = self._incidents.get(incident_id)
        return record.model_copy(deep=True) if record is not None else None

    async def list_incidents(self) -> list[IncidentRow]:
        return [record.model_copy(deep=True) for record in self._incidents.values()]

    async def set_alert_status(
        self, alert_id: int, *, status: AlertRecordStatus
    ) -> AlertRecord | None:
        for fingerprint, record in list(self._alerts.items()):
            if record.id == alert_id:
                updated = record.model_copy(update={"status": status})
                self._alerts[fingerprint] = updated
                return updated.model_copy(deep=True)
        return None

    async def suppress_alert(
        self, alert_id: int, *, until: datetime, reason: str
    ) -> AlertRecord | None:
        for fingerprint, record in list(self._alerts.items()):
            if record.id == alert_id:
                updated = record.model_copy(
                    update={
                        "status": "suppressed",
                        "suppressed_until": until,
                        "suppressed_by": reason,
                    }
                )
                self._alerts[fingerprint] = updated
                return updated.model_copy(deep=True)
        return None

    async def assign_incident_by_alert_id(
        self, alert_id: int, incident_id: str
    ) -> AlertRecord | None:
        for fingerprint, record in list(self._alerts.items()):
            if record.id == alert_id:
                updated = record.model_copy(update={"incident_id": incident_id})
                self._alerts[fingerprint] = updated
                return updated.model_copy(deep=True)
        return None

    async def touch_incident(
        self,
        incident_id: str,
        *,
        severity: Severity,
        updated_at: datetime,
    ) -> IncidentRow | None:
        record = self._incidents.get(incident_id)
        if record is None:
            return None
        updated = record.model_copy(
            update={
                "severity": _higher_severity(record.severity, severity),
                "updated_at": updated_at,
            }
        )
        self._incidents[incident_id] = updated
        return updated.model_copy(deep=True)

    async def update_incident_status(
        self,
        incident_id: str,
        *,
        status: str,
        updated_at: datetime,
    ) -> IncidentRow | None:
        record = self._incidents.get(incident_id)
        if record is None:
            return None
        updated = record.model_copy(update={"status": status, "updated_at": updated_at})
        self._incidents[incident_id] = updated
        return updated.model_copy(deep=True)

    async def list_open_incident_profiles(self) -> list[IncidentProfile]:
        active = [
            record
            for record in self._incidents.values()
            if record.status not in TERMINAL_INCIDENT_STATUSES
        ]
        active_ids = {record.id for record in active}
        tokens: dict[str, set[str]] = {record.id: set() for record in active}
        for alert in self._alerts.values():
            if alert.incident_id in active_ids:
                tokens[alert.incident_id].update(tokens_for(alert.service, alert.labels))
        return [
            IncidentProfile(incident_id=record.id, tokens=frozenset(tokens[record.id]))
            for record in active
            if tokens[record.id]
        ]


ALERTS_DDL: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS domain",
    """
    CREATE TABLE IF NOT EXISTS domain.incidents (
        id UUID PRIMARY KEY,
        title VARCHAR(256),
        status VARCHAR(32) NOT NULL,
        risk_level VARCHAR(4),
        severity VARCHAR(16),
        root_cause_id UUID,
        thread_id VARCHAR(64) NOT NULL UNIQUE,
        created_at TIMESTAMPTZ NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_incidents_status_created_at "
    "ON domain.incidents (status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_incidents_root_cause_id "
    "ON domain.incidents (root_cause_id)",
    """
    CREATE TABLE IF NOT EXISTS domain.alerts (
        id BIGSERIAL PRIMARY KEY,
        fingerprint VARCHAR(64) NOT NULL UNIQUE,
        service VARCHAR(128) NOT NULL,
        metric VARCHAR(128),
        severity VARCHAR(16) NOT NULL,
        labels JSONB NOT NULL DEFAULT '{}'::jsonb,
        status VARCHAR(16) NOT NULL,
        first_seen TIMESTAMPTZ NOT NULL,
        last_seen TIMESTAMPTZ NOT NULL,
        count INTEGER NOT NULL DEFAULT 1,
        raw_ref VARCHAR(255),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        incident_id UUID REFERENCES domain.incidents(id),
        suppressed_until TIMESTAMPTZ,
        suppressed_by VARCHAR(256)
    )
    """,
    "ALTER TABLE domain.alerts ADD COLUMN IF NOT EXISTS suppressed_until TIMESTAMPTZ",
    "ALTER TABLE domain.alerts ADD COLUMN IF NOT EXISTS suppressed_by VARCHAR(256)",
    "CREATE INDEX IF NOT EXISTS idx_alerts_service_first_seen "
    "ON domain.alerts (service, first_seen)",
    "CREATE INDEX IF NOT EXISTS idx_alerts_status ON domain.alerts (status)",
    "CREATE INDEX IF NOT EXISTS idx_alerts_last_seen ON domain.alerts (last_seen)",
    "CREATE INDEX IF NOT EXISTS idx_alerts_incident_id ON domain.alerts (incident_id)",
)

_ALERT_COLUMNS = (
    "id, fingerprint, service, metric, severity, labels, status, first_seen, last_seen, "
    "count, raw_ref, created_at, incident_id::text AS incident_id, "
    "suppressed_until, suppressed_by"
)
_INCIDENT_COLUMNS = (
    "id::text AS id, title, status, risk_level, severity, "
    "root_cause_id::text AS root_cause_id, thread_id, created_at, updated_at"
)


class IngestSqlExecutor(Protocol):
    async def fetch(
        self, sql: str, params: Mapping[str, object]
    ) -> list[Mapping[str, object]]: ...

    async def execute(
        self, sql: str, params: Mapping[str, object] | None = None
    ) -> None: ...


async def ensure_ingest_schema(executor: IngestSqlExecutor) -> None:
    """Create alerts/incidents tables and indexes (idempotent)."""
    for statement in ALERTS_DDL:
        await executor.execute(statement)


class PostgresIngestStore:
    """Postgres alerts/incidents store; fingerprint/thread uniqueness is the idempotency guard."""

    def __init__(self, executor: IngestSqlExecutor) -> None:
        self._executor = executor

    async def get_alert(self, fingerprint: str) -> AlertRecord | None:
        rows = await self._executor.fetch(
            f"SELECT {_ALERT_COLUMNS} FROM domain.alerts WHERE fingerprint = :fingerprint",
            {"fingerprint": fingerprint},
        )
        return _row_to_alert(rows[0]) if rows else None

    async def get_alert_by_id(self, alert_id: int) -> AlertRecord | None:
        rows = await self._executor.fetch(
            f"SELECT {_ALERT_COLUMNS} FROM domain.alerts WHERE id = :id",
            {"id": alert_id},
        )
        return _row_to_alert(rows[0]) if rows else None

    async def list_alerts(self) -> list[AlertRecord]:
        rows = await self._executor.fetch(
            f"SELECT {_ALERT_COLUMNS} FROM domain.alerts "
            "ORDER BY last_seen DESC, id DESC",
            {},
        )
        return [_row_to_alert(row) for row in rows]

    async def set_alert_status(
        self, alert_id: int, *, status: AlertRecordStatus
    ) -> AlertRecord | None:
        rows = await self._executor.fetch(
            "UPDATE domain.alerts SET status = :status WHERE id = :id "
            f"RETURNING {_ALERT_COLUMNS}",
            {"id": alert_id, "status": status},
        )
        return _row_to_alert(rows[0]) if rows else None

    async def suppress_alert(
        self, alert_id: int, *, until: datetime, reason: str
    ) -> AlertRecord | None:
        rows = await self._executor.fetch(
            "UPDATE domain.alerts SET status = 'suppressed', "
            "suppressed_until = :until, suppressed_by = :reason "
            "WHERE id = :id "
            f"RETURNING {_ALERT_COLUMNS}",
            {"id": alert_id, "until": until, "reason": reason},
        )
        return _row_to_alert(rows[0]) if rows else None

    async def assign_incident_by_alert_id(
        self, alert_id: int, incident_id: str
    ) -> AlertRecord | None:
        rows = await self._executor.fetch(
            "UPDATE domain.alerts SET incident_id = CAST(:incident_id AS uuid) "
            "WHERE id = :id "
            f"RETURNING {_ALERT_COLUMNS}",
            {"id": alert_id, "incident_id": incident_id},
        )
        return _row_to_alert(rows[0]) if rows else None

    async def create_alert(self, record: AlertRecord) -> AlertRecord | None:
        sql = (
            "INSERT INTO domain.alerts ("
            "fingerprint, service, metric, severity, labels, status, first_seen, last_seen, "
            "count, raw_ref, created_at, incident_id"
            ") VALUES ("
            ":fingerprint, :service, :metric, :severity, CAST(:labels AS jsonb), :status, "
            ":first_seen, :last_seen, :count, :raw_ref, :created_at, "
            "CAST(:incident_id AS uuid)"
            ") ON CONFLICT (fingerprint) DO NOTHING "
            f"RETURNING {_ALERT_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "fingerprint": record.fingerprint,
                "service": record.service,
                "metric": record.metric,
                "severity": record.severity,
                "labels": json.dumps(record.labels, ensure_ascii=False),
                "status": record.status,
                "first_seen": record.first_seen,
                "last_seen": record.last_seen,
                "count": record.count,
                "raw_ref": record.raw_ref,
                "created_at": record.created_at,
                "incident_id": record.incident_id,
            },
        )
        return _row_to_alert(rows[0]) if rows else None

    async def merge_alert(
        self,
        fingerprint: str,
        *,
        last_seen: datetime,
        status: AlertRecordStatus,
    ) -> AlertRecord | None:
        sql = (
            "UPDATE domain.alerts SET count = count + 1, "
            "last_seen = GREATEST(last_seen, :last_seen), status = :status "
            "WHERE fingerprint = :fingerprint "
            f"RETURNING {_ALERT_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {"fingerprint": fingerprint, "last_seen": last_seen, "status": status},
        )
        return _row_to_alert(rows[0]) if rows else None

    async def assign_alert_incident(
        self, fingerprint: str, incident_id: str
    ) -> AlertRecord | None:
        sql = (
            "UPDATE domain.alerts SET incident_id = CAST(:incident_id AS uuid) "
            "WHERE fingerprint = :fingerprint "
            f"RETURNING {_ALERT_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql, {"fingerprint": fingerprint, "incident_id": incident_id}
        )
        return _row_to_alert(rows[0]) if rows else None

    async def create_incident(self, record: IncidentRow) -> IncidentRow:
        sql = (
            "INSERT INTO domain.incidents ("
            "id, title, status, risk_level, severity, root_cause_id, thread_id, "
            "created_at, updated_at"
            ") VALUES ("
            "CAST(:id AS uuid), :title, :status, :risk_level, :severity, "
            "CAST(:root_cause_id AS uuid), :thread_id, :created_at, :updated_at"
            ") ON CONFLICT DO NOTHING "
            f"RETURNING {_INCIDENT_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {
                "id": record.id,
                "title": record.title,
                "status": record.status,
                "risk_level": record.risk_level,
                "severity": record.severity,
                "root_cause_id": record.root_cause_id,
                "thread_id": record.thread_id,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            },
        )
        if rows:
            return _row_to_incident(rows[0])
        raise RuntimeError(f"failed to create incident {record.id}")

    async def get_incident(self, incident_id: str) -> IncidentRow | None:
        rows = await self._executor.fetch(
            f"SELECT {_INCIDENT_COLUMNS} FROM domain.incidents "
            "WHERE id = CAST(:id AS uuid)",
            {"id": incident_id},
        )
        return _row_to_incident(rows[0]) if rows else None

    async def list_incidents(self) -> list[IncidentRow]:
        rows = await self._executor.fetch(
            f"SELECT {_INCIDENT_COLUMNS} FROM domain.incidents "
            "ORDER BY updated_at DESC, id DESC",
            {},
        )
        return [_row_to_incident(row) for row in rows]

    async def touch_incident(
        self,
        incident_id: str,
        *,
        severity: Severity,
        updated_at: datetime,
    ) -> IncidentRow | None:
        sql = (
            "UPDATE domain.incidents SET severity = CASE "
            "WHEN severity = 'critical' THEN 'critical' "
            "WHEN severity = 'warning' AND :severity = 'info' THEN 'warning' "
            "ELSE :severity END, "
            "updated_at = :updated_at "
            "WHERE id = CAST(:id AS uuid) "
            f"RETURNING {_INCIDENT_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql,
            {"id": incident_id, "severity": severity, "updated_at": updated_at},
        )
        return _row_to_incident(rows[0]) if rows else None

    async def update_incident_status(
        self,
        incident_id: str,
        *,
        status: str,
        updated_at: datetime,
    ) -> IncidentRow | None:
        sql = (
            "UPDATE domain.incidents SET status = :status, updated_at = :updated_at "
            "WHERE id = CAST(:id AS uuid) "
            f"RETURNING {_INCIDENT_COLUMNS}"
        )
        rows = await self._executor.fetch(
            sql, {"id": incident_id, "status": status, "updated_at": updated_at}
        )
        return _row_to_incident(rows[0]) if rows else None

    async def list_open_incident_profiles(self) -> list[IncidentProfile]:
        sql = (
            "SELECT a.incident_id::text AS incident_id, a.service, a.labels "
            "FROM domain.alerts a JOIN domain.incidents i ON i.id = a.incident_id "
            "WHERE a.incident_id IS NOT NULL "
            "AND i.status NOT IN ('done', 'escalated', 'failed') "
            "ORDER BY i.created_at, i.id, a.id"
        )
        rows = await self._executor.fetch(sql, {})
        tokens: dict[str, set[str]] = {}
        for row in rows:
            incident_id = str(row["incident_id"])
            service = str(row["service"])
            labels = _decode_labels(row.get("labels"))
            tokens.setdefault(incident_id, set()).update(tokens_for(service, labels))
        return [
            IncidentProfile(incident_id=incident_id, tokens=frozenset(values))
            for incident_id, values in tokens.items()
        ]


def _decode_labels(raw: object) -> dict[str, str]:
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if isinstance(parsed, Mapping):
            return {str(key): str(value) for key, value in parsed.items()}
        return {}
    if isinstance(raw, Mapping):
        return {str(key): str(value) for key, value in raw.items()}
    return {}


def _row_to_alert(row: Mapping[str, object]) -> AlertRecord:
    return AlertRecord.model_validate(
        {
            "id": int(str(row["id"])),
            "fingerprint": str(row["fingerprint"]),
            "service": str(row["service"]),
            "metric": row["metric"],
            "severity": row["severity"],
            "labels": _decode_labels(row.get("labels")),
            "status": row["status"],
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
            "count": int(str(row["count"])),
            "raw_ref": row["raw_ref"],
            "created_at": row["created_at"],
            "incident_id": row["incident_id"],
            "suppressed_until": row.get("suppressed_until"),
            "suppressed_by": row.get("suppressed_by"),
        }
    )


def _row_to_incident(row: Mapping[str, object]) -> IncidentRow:
    risk_level: RiskLevel | None = (
        row["risk_level"] if row["risk_level"] in {"L0", "L1", "L2"} else None
    )
    return IncidentRow.model_validate(
        {
            "id": str(row["id"]),
            "title": row["title"],
            "status": str(row["status"]),
            "risk_level": risk_level,
            "severity": row["severity"],
            "root_cause_id": row["root_cause_id"],
            "thread_id": str(row["thread_id"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    )


__all__ = [
    "ALERTS_DDL",
    "TERMINAL_INCIDENT_STATUSES",
    "InMemoryIngestStore",
    "IngestSqlExecutor",
    "IngestStore",
    "PostgresIngestStore",
    "ensure_ingest_schema",
]
