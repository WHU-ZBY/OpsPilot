"""Fingerprint dedup window: Redis SET NX PX fast path with DB-unique fallback (design 08 §7.2)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol


class DedupWindow(Protocol):
    async def acquire(self, fingerprint: str, ttl_s: float) -> bool: ...


class RedisSetClient(Protocol):
    def set(
        self, name: str, value: str, *, nx: bool = False, px: int | None = None
    ) -> Awaitable[object]: ...


class InMemoryDedupWindow:
    """Deterministic window store mirroring Redis ``SET NX PX``."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock if clock is not None else _utc_now
        self._expires: dict[str, datetime] = {}

    async def acquire(self, fingerprint: str, ttl_s: float) -> bool:
        now = self._clock()
        expires = self._expires.get(fingerprint)
        if expires is not None and expires > now:
            return False
        self._expires[fingerprint] = now + timedelta(seconds=ttl_s)
        return True


class RedisDedupWindow:
    """Uses ``alert:fp:{fp}`` with ``SET NX PX``; returns False when key already exists."""

    KEY_PREFIX = "alert:fp:"

    def __init__(self, client: RedisSetClient) -> None:
        self._client = client

    async def acquire(self, fingerprint: str, ttl_s: float) -> bool:
        ttl_ms = max(1, int(ttl_s * 1000))
        result = await self._client.set(
            f"{self.KEY_PREFIX}{fingerprint}", "1", nx=True, px=ttl_ms
        )
        return bool(result)


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "DedupWindow",
    "InMemoryDedupWindow",
    "RedisDedupWindow",
    "RedisSetClient",
]
