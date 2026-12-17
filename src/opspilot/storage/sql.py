"""Named-parameter SQL executor shared by domain repositories (design 06)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Protocol

import asyncpg


class SqlExecutor(Protocol):
    async def fetch(
        self,
        sql: str,
        params: Mapping[str, object],
    ) -> list[Mapping[str, object]]: ...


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

    async def execute(
        self,
        sql: str,
        params: Mapping[str, object] | None = None,
    ) -> None:
        bound_sql, values = bind_named_params(sql, params if params is not None else {})
        connection = await asyncpg.connect(self._dsn)
        try:
            await connection.execute(bound_sql, *values)
        finally:
            await connection.close()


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


__all__ = [
    "AsyncpgSqlExecutor",
    "SqlExecutor",
    "bind_named_params",
]
