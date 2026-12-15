"""Read-only source protocols injected behind adapters (no concrete impl leaks to nodes)."""

from __future__ import annotations

from typing import Protocol


class MetricsSource(Protocol):
    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        step: str = "60s",
    ) -> dict[str, object]: ...

    async def query(self, query: str) -> dict[str, object]: ...

    async def labels(self) -> dict[str, object]: ...

    async def series(self, match: str) -> dict[str, object]: ...


class LogsSource(Protocol):
    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        limit: int = 100,
    ) -> dict[str, object]: ...


class TopologySource(Protocol):
    async def lookup(self, service: str) -> dict[str, object]: ...


class GitSource(Protocol):
    async def recent_changes(self, service: str, limit: int = 5) -> dict[str, object]: ...
