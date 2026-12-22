"""In-memory idempotency cache for POST endpoints (interface 00 §6.1)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: dict[str, object]


class IdempotencyStore:
    """Caches first successful responses for 24h keyed by endpoint namespace + header key."""

    def __init__(
        self,
        *,
        ttl_s: float = 24 * 3600.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._ttl = timedelta(seconds=ttl_s)
        self._clock = clock if clock is not None else _utc_now
        self._entries: dict[str, tuple[datetime, StoredResponse]] = {}

    async def get(self, namespace: str, key: str | None) -> StoredResponse | None:
        if key is None:
            return None
        entry = self._entries.get(f"{namespace}:{key}")
        if entry is None:
            return None
        expires_at, response = entry
        if expires_at <= self._clock():
            self._entries.pop(f"{namespace}:{key}", None)
            return None
        return response

    async def put(
        self,
        namespace: str,
        key: str | None,
        *,
        status_code: int,
        body: dict[str, object],
    ) -> None:
        if key is None:
            return
        self._entries[f"{namespace}:{key}"] = (
            self._clock() + self._ttl,
            StoredResponse(status_code=status_code, body=body),
        )


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = ["IdempotencyStore", "StoredResponse"]
