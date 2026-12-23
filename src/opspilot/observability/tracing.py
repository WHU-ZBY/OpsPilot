"""Trace/span model, context propagation and in-memory trace store (design 12 §6.2)."""

from __future__ import annotations

import contextlib
import contextvars
import uuid
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from opspilot.observability.metrics import MetricsRegistry
from opspilot.observability.redact import Redactor

SpanKind = Literal["model", "tool", "retrieval", "approval", "node", "ingest"]
SpanStatus = Literal["ok", "error"]


@dataclass(frozen=True)
class TraceSpan:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    kind: SpanKind
    attrs: dict[str, object]
    start: datetime
    end: datetime
    status: SpanStatus = "ok"
    error: str | None = None
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, object]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_id": self.parent_id,
            "name": self.name,
            "kind": self.kind,
            "attrs": dict(self.attrs),
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "status": self.status,
            "error": self.error,
            "duration_ms": self.duration_ms,
        }


class SpanExporter(Protocol):
    def export(self, span: TraceSpan) -> None: ...


@dataclass
class SpanHandle:
    attrs: dict[str, object] = field(default_factory=dict)
    status: SpanStatus = "ok"
    error: str | None = None


class Tracer:
    """Bounded in-memory trace store that redacts, meters and exports spans."""

    def __init__(
        self,
        *,
        max_spans: int = 5000,
        exporters: Sequence[SpanExporter] = (),
        metrics: MetricsRegistry | None = None,
        redactor: Redactor | None = None,
        clock: Any | None = None,
    ) -> None:
        self._max_spans = max(1, max_spans)
        self._spans: deque[TraceSpan] = deque(maxlen=self._max_spans)
        self._exporters = list(exporters)
        self._metrics = metrics if metrics is not None else MetricsRegistry()
        self._redactor = redactor if redactor is not None else Redactor()
        self._clock = clock if clock is not None else _utc_now

    @property
    def metrics(self) -> MetricsRegistry:
        return self._metrics

    def record(self, span: TraceSpan) -> None:
        duration = span.duration_ms
        if duration == 0.0:
            duration = max(0.0, (span.end - span.start).total_seconds() * 1000.0)
        sanitized = replace(
            span,
            attrs=dict(self._redactor.redact(span.attrs)),
            error=self._redactor.redact_text(span.error) if span.error else None,
            duration_ms=round(duration, 3),
        )
        self._spans.append(sanitized)
        self._metrics.observe_span(sanitized)
        for exporter in self._exporters:
            try:
                exporter.export(sanitized)
            except Exception:
                self._metrics.inc(
                    "ops_observability_export_failures_total",
                    {"exporter": type(exporter).__name__},
                )

    def spans(self, trace_id: str | None = None) -> list[TraceSpan]:
        if trace_id is None:
            return list(self._spans)
        return [span for span in self._spans if span.trace_id == trace_id]

    def trace(self, trace_id: str) -> list[TraceSpan]:
        return self.spans(trace_id)

    def clear(self) -> None:
        self._spans.clear()


_ACTIVE_TRACER: contextvars.ContextVar[Tracer | None] = contextvars.ContextVar(
    "opspilot_active_tracer", default=None
)
_ACTIVE_TRACE: contextvars.ContextVar[tuple[str, str | None] | None] = (
    contextvars.ContextVar("opspilot_active_trace", default=None)
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def current_tracer() -> Tracer | None:
    return _ACTIVE_TRACER.get()


def current_trace_id() -> str | None:
    active = _ACTIVE_TRACE.get()
    return active[0] if active is not None else None


@contextmanager
def trace_scope(tracer: Tracer, trace_id: str | None = None) -> Iterator[Tracer]:
    """Activate a tracer + trace id for all spans emitted within this async context."""
    resolved_trace = trace_id if trace_id is not None else uuid.uuid4().hex
    tracer_token = _ACTIVE_TRACER.set(tracer)
    trace_token = _ACTIVE_TRACE.set((resolved_trace, None))
    try:
        yield tracer
    finally:
        _ACTIVE_TRACE.reset(trace_token)
        _ACTIVE_TRACER.reset(tracer_token)


@contextlib.contextmanager
def span_scope(
    name: str,
    kind: SpanKind,
    *,
    attrs: Mapping[str, object] | None = None,
    trace_id: str | None = None,
    tracer: Tracer | None = None,
) -> Iterator[SpanHandle]:
    """Open a child span; no-ops when no tracer is active or injected."""
    active_tracer = tracer if tracer is not None else _ACTIVE_TRACER.get()
    parent = _ACTIVE_TRACE.get()
    effective_trace = trace_id or (parent[0] if parent is not None else None)
    if active_tracer is None:
        yield SpanHandle(attrs=dict(attrs or {}))
        return
    if effective_trace is None:
        effective_trace = uuid.uuid4().hex
    span_id = uuid.uuid4().hex
    start = datetime.now(UTC)
    handle = SpanHandle(attrs=dict(attrs or {}))
    token = _ACTIVE_TRACE.set((effective_trace, span_id))
    try:
        yield handle
    except Exception as exc:
        handle.status = "error"
        handle.error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        _ACTIVE_TRACE.reset(token)
        end = datetime.now(UTC)
        parent_id = (
            parent[1]
            if parent is not None and parent[0] == effective_trace
            else None
        )
        active_tracer.record(
            TraceSpan(
                trace_id=effective_trace,
                span_id=span_id,
                parent_id=parent_id,
                name=name,
                kind=kind,
                attrs=handle.attrs,
                start=start,
                end=end,
                status=handle.status,
                error=handle.error,
                duration_ms=round(max(0.0, (end - start).total_seconds() * 1000.0), 3),
            )
        )


def record_span(
    name: str,
    kind: SpanKind,
    *,
    attrs: Mapping[str, object] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    status: SpanStatus = "ok",
    error: str | None = None,
    trace_id: str | None = None,
    tracer: Tracer | None = None,
) -> TraceSpan | None:
    """Record a completed span on the active (or injected) tracer."""
    active_tracer = tracer if tracer is not None else _ACTIVE_TRACER.get()
    if active_tracer is None:
        return None
    parent = _ACTIVE_TRACE.get()
    effective_trace = trace_id or (parent[0] if parent is not None else None)
    if effective_trace is None:
        effective_trace = uuid.uuid4().hex
    start_ts = start if start is not None else datetime.now(UTC)
    end_ts = end if end is not None else datetime.now(UTC)
    span = TraceSpan(
        trace_id=effective_trace,
        span_id=uuid.uuid4().hex,
        parent_id=(
            parent[1]
            if parent is not None and tracer is None and parent[0] == effective_trace
            else None
        ),
        name=name,
        kind=kind,
        attrs=dict(attrs or {}),
        start=start_ts,
        end=end_ts,
        status=status,
        error=error,
        duration_ms=round(max(0.0, (end_ts - start_ts).total_seconds() * 1000.0), 3),
    )
    active_tracer.record(span)
    return span


def publish_gateway_span(span: Any) -> None:
    """Adapter: forward models.gateway.Span to the active tracer (keeps on_span tests intact)."""
    active_tracer = _ACTIVE_TRACER.get()
    if active_tracer is None:
        return
    active = _ACTIVE_TRACE.get()
    trace_id = str(getattr(span, "trace_id", "") or (active[0] if active else uuid.uuid4().hex))
    parent_id = (
        active[1]
        if active is not None and active[0] == trace_id
        else None
    )
    start = getattr(span, "start", None)
    end = getattr(span, "end", None)
    if not isinstance(start, datetime):
        start = datetime.now(UTC)
    if not isinstance(end, datetime):
        end = start
    active_tracer.record(
        TraceSpan(
            trace_id=trace_id,
            span_id=str(getattr(span, "span_id", uuid.uuid4().hex)),
            parent_id=parent_id,
            name=str(getattr(span, "name", "model.chat")),
            kind="model",
            attrs=dict(getattr(span, "attrs", {}) or {}),
            start=start,
            end=end,
            status="error" if getattr(span, "status", "ok") == "error" else "ok",
            error=getattr(span, "error", None),
            duration_ms=max(0.0, (end - start).total_seconds() * 1000.0),
        )
    )


__all__ = [
    "SpanExporter",
    "SpanHandle",
    "SpanKind",
    "SpanStatus",
    "TraceSpan",
    "Tracer",
    "current_trace_id",
    "current_tracer",
    "publish_gateway_span",
    "record_span",
    "span_scope",
    "trace_scope",
]
