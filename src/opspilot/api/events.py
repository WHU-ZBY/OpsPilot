"""In-memory event broker and SSE stream generator (interface 02 §5)."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from starlette.requests import Request

HEARTBEAT_INTERVAL_SECONDS = 15.0
SSE_RETRY_MS = 5000


@dataclass(frozen=True)
class StreamEvent:
    id: str
    event: str
    data: dict[str, Any]

    def to_sse_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "event": self.event,
            "data": json.dumps(self.data, ensure_ascii=False),
        }

    def category(self) -> str:
        return f"{self.event.split('.', 1)[0]}s"


class EventBroker:
    """Broadcasts SSE events to subscribers; keeps a bounded replay history."""

    def __init__(self, history_size: int = 256) -> None:
        self._counter = 0
        self._history: deque[StreamEvent] = deque(maxlen=history_size)
        self._subscribers: set[asyncio.Queue[StreamEvent]] = set()

    def publish(self, event: str, data: dict[str, Any]) -> StreamEvent:
        self._counter += 1
        stream_event = StreamEvent(id=str(self._counter), event=event, data=data)
        self._history.append(stream_event)
        for queue in list(self._subscribers):
            queue.put_nowait(stream_event)
        return stream_event

    @asynccontextmanager
    async def subscribe(
        self, last_event_id: str | None = None
    ) -> AsyncIterator[asyncio.Queue[StreamEvent]]:
        queue: asyncio.Queue[StreamEvent] = asyncio.Queue()
        if last_event_id is not None:
            try:
                after = int(last_event_id)
            except ValueError:
                after = 0
            for stream_event in self._history:
                if int(stream_event.id) > after:
                    queue.put_nowait(stream_event)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)


async def event_stream(
    broker: EventBroker,
    request: Request,
    last_event_id: str | None = None,
    scopes: set[str] | None = None,
    heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
) -> AsyncIterator[dict[str, Any]]:
    async with broker.subscribe(last_event_id) as queue:
        yield {"retry": SSE_RETRY_MS}
        while True:
            if await request.is_disconnected():
                return
            try:
                stream_event = await asyncio.wait_for(
                    queue.get(), timeout=heartbeat_interval
                )
            except TimeoutError:
                heartbeat = {"ts": datetime.now(UTC).isoformat()}
                yield {"event": "heartbeat", "data": json.dumps(heartbeat)}
                continue
            if scopes is not None and stream_event.category() not in scopes:
                continue
            yield stream_event.to_sse_dict()
