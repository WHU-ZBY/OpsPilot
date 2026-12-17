"""Postgres checkpointer pool with an isolated schema (design 06 §5)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@asynccontextmanager
async def open_postgres_checkpointer(
    database_url: str,
    *,
    schema: str = "langgraph",
    min_size: int = 1,
    max_size: int = 10,
) -> AsyncIterator[AsyncPostgresSaver]:
    """Open a pooled ``AsyncPostgresSaver`` confined to ``schema`` and run migrations."""
    if not _SCHEMA_RE.match(schema):
        raise ValueError(f"invalid checkpoint schema: {schema!r}")
    if min_size < 0 or max_size < 1 or max_size < min_size:
        raise ValueError(f"invalid checkpoint pool sizes: min={min_size}, max={max_size}")
    pool: AsyncConnectionPool[AsyncConnection[dict[str, Any]]] = AsyncConnectionPool(
        conninfo=database_url,
        min_size=min_size,
        max_size=max_size,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={schema}",
        },
        open=False,
    )
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn:
            await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
    finally:
        await pool.close()


__all__ = ["open_postgres_checkpointer"]
