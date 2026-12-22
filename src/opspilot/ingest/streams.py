"""Redis Streams consumer group: ACK, retry/backoff, DLQ replay and cancel (interface 02 §4)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import structlog

from opspilot.models import AlertEvent

logger = structlog.get_logger(__name__)

ALERTS_STREAM = "alerts:stream"
ALERTS_DLQ = "alerts:dlq"
WORKERS_GROUP = "workers"

AlertHandler = Callable[[AlertEvent], Awaitable[object]]
EntryOutcome = Literal["acked", "retried", "dead_lettered", "cancelled"]


@dataclass
class ConsumeReport:
    """Entry ids by outcome for one ``consume_once`` pass."""

    acked: list[str] = field(default_factory=list)
    retried: list[str] = field(default_factory=list)
    dead_lettered: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.acked or self.retried or self.dead_lettered or self.cancelled)


class CancelRegistry(Protocol):
    async def request(self, incident_id: str) -> None: ...

    async def is_cancelled(self, incident_id: str) -> bool: ...


class RedisCancelRegistry:
    """Redis flag ``incident:{id}:cancel`` used to skip cancelled work (design 06 §7)."""

    def __init__(self, client: Any, *, ttl_s: float = 3600.0) -> None:
        self._client = client
        self._ttl_s = ttl_s

    @staticmethod
    def key(incident_id: str) -> str:
        return f"incident:{incident_id}:cancel"

    async def request(self, incident_id: str) -> None:
        await self._client.set(self.key(incident_id), "1", ex=max(1, int(self._ttl_s)))

    async def is_cancelled(self, incident_id: str) -> bool:
        result: object = await self._client.exists(self.key(incident_id))
        return bool(result)


def cancel_check_for(
    registry: CancelRegistry, *, label: str = "incident_id"
) -> Callable[[AlertEvent], Awaitable[bool]]:
    async def check(event: AlertEvent) -> bool:
        incident_id = event.labels.get(label)
        if not incident_id:
            return False
        return await registry.is_cancelled(incident_id)

    return check


class AlertStreamConsumer:
    """Consumes ``alerts:stream`` via group ``workers``; retries with backoff, then DLQ."""

    def __init__(
        self,
        client: Any,
        *,
        stream: str = ALERTS_STREAM,
        dlq: str = ALERTS_DLQ,
        group: str = WORKERS_GROUP,
        consumer: str = "worker-1",
        max_delivery: int = 5,
        retry_base_delay_s: float = 0.5,
        reclaim_idle_ms: int | None = 60_000,
        sleeper: Callable[[float], Awaitable[object]] | None = None,
        clock: Callable[[], datetime] | None = None,
        cancel_check: Callable[[AlertEvent], Awaitable[bool]] | None = None,
    ) -> None:
        if max_delivery < 1:
            raise ValueError("max_delivery must be at least 1")
        if retry_base_delay_s < 0:
            raise ValueError("retry_base_delay_s must be non-negative")
        if reclaim_idle_ms is not None and reclaim_idle_ms < 0:
            raise ValueError("reclaim_idle_ms must be non-negative")
        self._client = client
        self.stream = stream
        self.dlq = dlq
        self.group = group
        self.consumer = consumer
        self._max_delivery = max_delivery
        self._retry_base_delay_s = retry_base_delay_s
        self._reclaim_idle_ms = reclaim_idle_ms
        self._sleeper = sleeper if sleeper is not None else asyncio.sleep
        self._clock = clock if clock is not None else _utc_now
        self._cancel_check = cancel_check
        self._group_ready = False

    async def ensure_group(self) -> None:
        if self._group_ready:
            return
        try:
            await self._client.xgroup_create(
                self.stream, self.group, id="0", mkstream=True
            )
        except Exception as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self._group_ready = True

    async def publish(
        self,
        alert: AlertEvent,
        *,
        traceparent: str | None = None,
        attempts: int = 1,
    ) -> str:
        fields = {"event": alert.model_dump_json(), "attempts": str(attempts)}
        if traceparent:
            fields["traceparent"] = traceparent
        entry_id = await self._client.xadd(self.stream, fields)
        return _text(entry_id)

    async def consume_once(
        self,
        handler: AlertHandler,
        *,
        count: int = 10,
        block_ms: int | None = 1000,
    ) -> ConsumeReport:
        await self.ensure_group()
        report = ConsumeReport()
        if self._reclaim_idle_ms is not None:
            await self._reclaim_into(handler, report, count=count)
        if block_ms is None:
            response: Any = await self._client.xreadgroup(
                self.group, self.consumer, {self.stream: ">"}, count=count
            )
        else:
            response = await self._client.xreadgroup(
                self.group,
                self.consumer,
                {self.stream: ">"},
                count=count,
                block=block_ms,
            )
        if not response:
            return report
        for entry_group in response:
            _stream_name, entries = entry_group
            await self._process_entries(handler, report, entries)
        return report

    async def reclaim_pending(
        self, handler: AlertHandler, *, count: int = 10
    ) -> ConsumeReport:
        """Reclaim pending entries left behind by crashed consumers and process them."""
        await self.ensure_group()
        report = ConsumeReport()
        await self._reclaim_into(handler, report, count=count)
        return report

    async def _reclaim_into(
        self, handler: AlertHandler, report: ConsumeReport, *, count: int
    ) -> None:
        if self._reclaim_idle_ms is None:
            return
        claimed: Any = await self._client.xautoclaim(
            self.stream,
            self.group,
            self.consumer,
            self._reclaim_idle_ms,
            start_id="0-0",
            count=count,
        )
        if claimed and len(claimed) > 1 and claimed[1]:
            await self._process_entries(handler, report, claimed[1])

    async def _process_entries(
        self, handler: AlertHandler, report: ConsumeReport, entries: Any
    ) -> None:
        for entry_id, raw_fields in entries:
            entry_id_text = _text(entry_id)
            fields = _decode_fields(raw_fields)
            outcome = await self._handle_entry(handler, entry_id_text, fields)
            if outcome == "acked":
                report.acked.append(entry_id_text)
            elif outcome == "retried":
                report.retried.append(entry_id_text)
            elif outcome == "dead_lettered":
                report.dead_lettered.append(entry_id_text)
            else:
                report.cancelled.append(entry_id_text)

    async def replay_dlq(self, *, limit: int = 100) -> int:
        await self.ensure_group()
        entries: Any = await self._client.xrange(
            self.dlq, min="-", max="+", count=limit
        )
        replayed = 0
        if not entries:
            return replayed
        for entry_id, raw_fields in entries:
            fields = _decode_fields(raw_fields)
            original = fields.get("original")
            if not original:
                logger.warning("dlq_entry_missing_original", entry_id=_text(entry_id))
                continue
            replay_fields = {"event": original, "attempts": "1"}
            if fields.get("traceparent"):
                replay_fields["traceparent"] = fields["traceparent"]
            await self._client.xadd(self.stream, replay_fields)
            await self._client.xdel(self.dlq, _text(entry_id))
            replayed += 1
        return replayed

    async def run(
        self,
        handler: AlertHandler,
        stop: asyncio.Event,
        *,
        count: int = 10,
        block_ms: int | None = 1000,
    ) -> None:
        while not stop.is_set():
            report = await self.consume_once(
                handler, count=count, block_ms=block_ms
            )
            if report.empty and block_ms is None:
                await self._sleeper(0.1)

    async def _handle_entry(
        self, handler: AlertHandler, entry_id: str, fields: dict[str, str]
    ) -> EntryOutcome:
        attempts = _parse_attempts(fields.get("attempts"))
        traceparent = fields.get("traceparent") or None
        try:
            raw_event = fields.get("event")
            if raw_event is None:
                raise ValueError("stream entry missing 'event' field")
            event = AlertEvent.model_validate_json(raw_event)
            if self._cancel_check is not None and await self._cancel_check(event):
                await self._client.xack(self.stream, self.group, entry_id)
                return "cancelled"
            await handler(event)
        except Exception as exc:
            return await self._fail_entry(
                entry_id, fields, attempts, traceparent, exc
            )
        await self._client.xack(self.stream, self.group, entry_id)
        return "acked"

    async def _fail_entry(
        self,
        entry_id: str,
        fields: dict[str, str],
        attempts: int,
        traceparent: str | None,
        exc: Exception,
    ) -> EntryOutcome:
        if attempts >= self._max_delivery:
            dlq_fields = {
                "original": fields.get("event", ""),
                "error": json.dumps(
                    {"code": _error_code(exc), "message": str(exc)},
                    ensure_ascii=False,
                ),
                "attempts": str(attempts),
                "failed_at": self._clock().isoformat(),
            }
            if traceparent:
                dlq_fields["traceparent"] = traceparent
            await self._client.xadd(self.dlq, dlq_fields)
            await self._client.xack(self.stream, self.group, entry_id)
            logger.warning(
                "alert_dead_lettered",
                entry_id=entry_id,
                attempts=attempts,
                error=str(exc),
            )
            return "dead_lettered"

        delay = self._retry_base_delay_s * (2 ** (attempts - 1))
        if delay > 0:
            await self._sleeper(delay)
        await self._client.xack(self.stream, self.group, entry_id)
        redelivery_fields = {
            "event": fields.get("event", ""),
            "attempts": str(attempts + 1),
        }
        if traceparent:
            redelivery_fields["traceparent"] = traceparent
        await self._client.xadd(self.stream, redelivery_fields)
        logger.info(
            "alert_retry_scheduled",
            entry_id=entry_id,
            attempts=attempts + 1,
            error=str(exc),
        )
        return "retried"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def _decode_fields(raw: object) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {_text(key): _text(value) for key, value in raw.items()}


def _parse_attempts(raw: str | None) -> int:
    if raw is None:
        return 1
    try:
        return max(1, int(raw))
    except ValueError:
        return 1


def _error_code(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    return "ERR_CONSUME"


__all__ = [
    "ALERTS_DLQ",
    "ALERTS_STREAM",
    "WORKERS_GROUP",
    "AlertHandler",
    "AlertStreamConsumer",
    "CancelRegistry",
    "ConsumeReport",
    "RedisCancelRegistry",
    "cancel_check_for",
]
