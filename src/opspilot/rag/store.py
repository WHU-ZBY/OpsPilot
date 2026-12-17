"""RAG stores: in-memory dual-route index and Postgres SQL adapter over an injected executor."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Protocol

import asyncpg

from opspilot.rag.permissions import (
    PermissionFilter,
    build_keyword_sql,
    build_vector_sql,
)
from opspilot.rag.schemas import Chunk, ChunkHit, ChunkRole
from opspilot.rag.text import tokenize


class RagStore(Protocol):
    async def keyword_search(
        self,
        query: str,
        predicate: PermissionFilter,
        limit: int,
    ) -> list[ChunkHit]: ...

    async def vector_search(
        self,
        embedding: Sequence[float],
        predicate: PermissionFilter,
        limit: int,
    ) -> list[ChunkHit]: ...

    async def get_parent(
        self,
        parent_id: str,
        predicate: PermissionFilter,
    ) -> ChunkHit | None: ...


class SqlExecutor(Protocol):
    async def fetch(
        self,
        sql: str,
        params: Mapping[str, object],
    ) -> list[Mapping[str, object]]: ...


def _chunk_to_hit(chunk: Chunk, score: float) -> ChunkHit:
    return ChunkHit(
        chunk_id=chunk.chunk_id,
        playbook_id=chunk.playbook_id,
        parent_id=chunk.parent_id,
        chunk_role=chunk.chunk_role,
        content=chunk.content,
        heading_path=chunk.heading_path,
        context_header=chunk.context_header,
        score=score,
    )


class InMemoryChunkStore:
    """Deterministic dual-route store for tests/demo; mirrors the Postgres predicate semantics."""

    def __init__(self) -> None:
        self._chunks: dict[str, Chunk] = {}

    async def upsert(self, chunks: Sequence[Chunk]) -> None:
        playbook_ids = {chunk.playbook_id for chunk in chunks}
        stale = [
            chunk_id
            for chunk_id, chunk in self._chunks.items()
            if chunk.playbook_id in playbook_ids
        ]
        for chunk_id in stale:
            del self._chunks[chunk_id]
        self.seed(chunks)

    def seed(self, chunks: Sequence[Chunk]) -> None:
        for chunk in chunks:
            self._chunks[chunk.chunk_id] = chunk

    async def keyword_search(
        self,
        query: str,
        predicate: PermissionFilter,
        limit: int,
    ) -> list[ChunkHit]:
        terms = tokenize(query)
        hits: list[ChunkHit] = []
        for chunk in self._chunks.values():
            if chunk.chunk_role != "child" or not predicate.matches(chunk):
                continue
            text = (
                f"{chunk.heading_path} {chunk.context_header or ''} {chunk.content}"
            ).lower()
            score = float(sum(text.count(term) for term in terms))
            if score > 0:
                hits.append(_chunk_to_hit(chunk, score))
        hits.sort(key=lambda hit: (-hit.score, hit.chunk_id))
        return hits[:limit]

    async def vector_search(
        self,
        embedding: Sequence[float],
        predicate: PermissionFilter,
        limit: int,
    ) -> list[ChunkHit]:
        hits: list[ChunkHit] = []
        for chunk in self._chunks.values():
            if (
                chunk.chunk_role != "child"
                or not predicate.matches(chunk)
                or chunk.embedding is None
            ):
                continue
            score = _cosine(embedding, chunk.embedding)
            if score > 0:
                hits.append(_chunk_to_hit(chunk, score))
        hits.sort(key=lambda hit: (-hit.score, hit.chunk_id))
        return hits[:limit]

    async def get_parent(
        self,
        parent_id: str,
        predicate: PermissionFilter,
    ) -> ChunkHit | None:
        chunk = self._chunks.get(parent_id)
        if chunk is None or chunk.chunk_role != "parent":
            return None
        if not predicate.matches(chunk):
            return None
        return _chunk_to_hit(chunk, 0.0)


class PostgresRagStore:
    """pgvector + tsvector store built on shared fail-closed predicate SQL builders."""

    def __init__(self, executor: SqlExecutor) -> None:
        self._executor = executor

    async def keyword_search(
        self,
        query: str,
        predicate: PermissionFilter,
        limit: int,
    ) -> list[ChunkHit]:
        sql, params = build_keyword_sql(query, predicate, limit=limit)
        rows = await self._executor.fetch(sql, params)
        return [_row_to_hit(row) for row in rows]

    async def vector_search(
        self,
        embedding: Sequence[float],
        predicate: PermissionFilter,
        limit: int,
    ) -> list[ChunkHit]:
        sql, params = build_vector_sql(embedding, predicate, limit=limit)
        rows = await self._executor.fetch(sql, params)
        return [_row_to_hit(row) for row in rows]

    async def get_parent(
        self,
        parent_id: str,
        predicate: PermissionFilter,
    ) -> ChunkHit | None:
        predicate_sql, params = predicate.sql()
        params["chunk_id"] = parent_id
        rows = await self._executor.fetch(
            "SELECT c.id AS chunk_id, c.playbook_id, c.parent_id, c.chunk_role, "
            "c.content, c.heading_path, c.context_header, 0.0 AS score "
            "FROM playbook_chunks c JOIN playbooks p ON p.id = c.playbook_id "
            f"WHERE {predicate_sql} AND c.id = :chunk_id "
            "AND c.chunk_role = 'parent' LIMIT 1",
            params,
        )
        return _row_to_hit(rows[0]) if rows else None


class AsyncpgSqlExecutor:
    """Executes named-parameter SQL via asyncpg, binding :name placeholders per call."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    async def fetch(
        self,
        sql: str,
        params: Mapping[str, object],
    ) -> list[Mapping[str, object]]:
        bound_sql, values = bind_named_params(sql, params)
        connection = await asyncpg.connect(self._dsn)
        try:
            rows = await connection.fetch(bound_sql, *values)
        finally:
            await connection.close()
        return [dict(row) for row in rows]


_NAMED_PARAM_RE = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")


def bind_named_params(
    sql: str,
    params: Mapping[str, object],
) -> tuple[str, list[object]]:
    """Convert :name placeholders to $N positional params preserving first-use order."""
    positions: dict[str, int] = {}
    values: list[object] = []

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in params:
            raise KeyError(f"missing SQL param: {name}")
        if name not in positions:
            positions[name] = len(values) + 1
            values.append(params[name])
        return f"${positions[name]}"

    return _NAMED_PARAM_RE.sub(replace, sql), values


def _row_to_hit(row: Mapping[str, object]) -> ChunkHit:
    raw_role = row.get("chunk_role", "child")
    chunk_role: ChunkRole = "parent" if raw_role == "parent" else "child"
    parent_id = row.get("parent_id")
    context_header = row.get("context_header")
    raw_score = row.get("score", 0.0)
    score = float(raw_score) if isinstance(raw_score, int | float) else 0.0
    return ChunkHit(
        chunk_id=str(row["chunk_id"]),
        playbook_id=str(row["playbook_id"]),
        parent_id=str(parent_id) if parent_id is not None else None,
        chunk_role=chunk_role,
        content=str(row.get("content", "")),
        heading_path=str(row.get("heading_path") or ""),
        context_header=str(context_header) if context_header is not None else None,
        score=score,
    )


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


__all__ = [
    "AsyncpgSqlExecutor",
    "InMemoryChunkStore",
    "PostgresRagStore",
    "RagStore",
    "SqlExecutor",
    "bind_named_params",
]
