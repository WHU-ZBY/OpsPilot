"""Layered memory repository (design 06 §6.11; FR-9)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel

MemoryKind = Literal["episodic", "semantic", "procedural"]


class MemoryRecord(BaseModel):
    """A row of ``domain.memory`` (design 06 §6.11; interface 04 §3.1)."""

    id: str
    kind: MemoryKind
    ref_id: str | None = None
    content: str
    embedding: list[float] | None = None
    expires_at: datetime | None = None
    created_at: datetime


class MemoryStore(Protocol):
    async def add(self, record: MemoryRecord) -> MemoryRecord: ...

    async def get(self, memory_id: str) -> MemoryRecord | None: ...

    async def delete(self, memory_id: str) -> MemoryRecord | None: ...

    async def search(
        self,
        query: str,
        *,
        kind: MemoryKind | None = None,
        ref_id: str | None = None,
        now: datetime,
        limit: int = 20,
    ) -> list[MemoryRecord]: ...


class InMemoryMemoryStore:
    """Deterministic in-memory memory store mirroring the Postgres semantics."""

    def __init__(self) -> None:
        self._records: dict[str, MemoryRecord] = {}

    async def add(self, record: MemoryRecord) -> MemoryRecord:
        existing = self._records.get(record.id)
        if existing is not None:
            return existing.model_copy(deep=True)
        self._records[record.id] = record.model_copy(deep=True)
        return record.model_copy(deep=True)

    async def get(self, memory_id: str) -> MemoryRecord | None:
        record = self._records.get(memory_id)
        return record.model_copy(deep=True) if record is not None else None

    async def delete(self, memory_id: str) -> MemoryRecord | None:
        record = self._records.pop(memory_id, None)
        return record.model_copy(deep=True) if record is not None else None

    async def search(
        self,
        query: str,
        *,
        kind: MemoryKind | None = None,
        ref_id: str | None = None,
        now: datetime,
        limit: int = 20,
    ) -> list[MemoryRecord]:
        needle = query.casefold()
        matched = [
            record
            for record in self._records.values()
            if (record.expires_at is None or record.expires_at > now)
            and (kind is None or record.kind == kind)
            and (ref_id is None or record.ref_id == ref_id)
            and (not needle or needle in record.content.casefold())
        ]
        matched.sort(key=lambda record: (record.created_at, record.id), reverse=True)
        return [record.model_copy(deep=True) for record in matched[:limit]]


MEMORY_DDL: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS domain",
    """
    CREATE TABLE IF NOT EXISTS domain.memory (
        id UUID PRIMARY KEY,
        kind VARCHAR(16) NOT NULL,
        ref_id VARCHAR(128),
        content TEXT NOT NULL,
        embedding JSONB,
        expires_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_memory_kind_created_at "
    "ON domain.memory (kind, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_memory_expires_at ON domain.memory (expires_at)",
)

_COLUMNS = (
    "id::text AS id, kind, ref_id, content, embedding, expires_at, created_at"
)


class MemorySqlExecutor(Protocol):
    async def fetch(
        self, sql: str, params: Mapping[str, object]
    ) -> list[Mapping[str, object]]: ...

    async def execute(
        self, sql: str, params: Mapping[str, object] | None = None
    ) -> None: ...


async def ensure_memory_schema(executor: MemorySqlExecutor) -> None:
    """Create the memory table/indexes (idempotent)."""
    for statement in MEMORY_DDL:
        await executor.execute(statement)


class PostgresMemoryStore:
    """Postgres memory store; vector recall falls back to ILIKE for the MVP."""

    def __init__(self, executor: MemorySqlExecutor) -> None:
        self._executor = executor

    async def add(self, record: MemoryRecord) -> MemoryRecord:
        sql = (
            "INSERT INTO domain.memory "
            "(id, kind, ref_id, content, embedding, expires_at, created_at) "
            "VALUES (CAST(:id AS uuid), :kind, :ref_id, :content, "
            "CAST(:embedding AS jsonb), :expires_at, :created_at) "
            "ON CONFLICT (id) DO NOTHING "
            f"RETURNING {_COLUMNS}"
        )
        rows = await self._executor.fetch(sql, _params_for(record))
        if rows:
            return _row_to_record(rows[0])
        existing = await self.get(record.id)
        if existing is not None:
            return existing
        raise RuntimeError(f"failed to store memory {record.id}")

    async def get(self, memory_id: str) -> MemoryRecord | None:
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.memory WHERE id = CAST(:id AS uuid)",
            {"id": memory_id},
        )
        return _row_to_record(rows[0]) if rows else None

    async def delete(self, memory_id: str) -> MemoryRecord | None:
        rows = await self._executor.fetch(
            "DELETE FROM domain.memory WHERE id = CAST(:id AS uuid) "
            f"RETURNING {_COLUMNS}",
            {"id": memory_id},
        )
        return _row_to_record(rows[0]) if rows else None

    async def search(
        self,
        query: str,
        *,
        kind: MemoryKind | None = None,
        ref_id: str | None = None,
        now: datetime,
        limit: int = 20,
    ) -> list[MemoryRecord]:
        clauses = ["(expires_at IS NULL OR expires_at > :now)"]
        params: dict[str, object] = {"now": now, "limit": limit}
        if kind is not None:
            clauses.append("kind = :kind")
            params["kind"] = kind
        if ref_id is not None:
            clauses.append("ref_id = :ref_id")
            params["ref_id"] = ref_id
        if query:
            clauses.append("content ILIKE :pattern")
            params["pattern"] = f"%{_escape_like(query)}%"
        rows = await self._executor.fetch(
            f"SELECT {_COLUMNS} FROM domain.memory WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC, id DESC LIMIT :limit",
            params,
        )
        return [_row_to_record(row) for row in rows]


def _params_for(record: MemoryRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "kind": record.kind,
        "ref_id": record.ref_id,
        "content": record.content,
        "embedding": (
            json.dumps(record.embedding) if record.embedding is not None else None
        ),
        "expires_at": record.expires_at,
        "created_at": record.created_at,
    }


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_record(row: Mapping[str, object]) -> MemoryRecord:
    raw_embedding = row.get("embedding")
    if isinstance(raw_embedding, str):
        embedding: list[float] | None = json.loads(raw_embedding)
    elif isinstance(raw_embedding, list):
        embedding = [float(value) for value in raw_embedding]
    else:
        embedding = None
    return MemoryRecord.model_validate(
        {
            "id": str(row["id"]),
            "kind": row["kind"],
            "ref_id": row["ref_id"],
            "content": row["content"],
            "embedding": embedding,
            "expires_at": row["expires_at"],
            "created_at": row["created_at"],
        }
    )


__all__ = [
    "MEMORY_DDL",
    "InMemoryMemoryStore",
    "MemoryKind",
    "MemoryRecord",
    "MemorySqlExecutor",
    "MemoryStore",
    "PostgresMemoryStore",
    "ensure_memory_schema",
]
