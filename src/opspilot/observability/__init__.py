"""Observability: traces, metrics, redaction, failure layering, exporters and replay."""

from opspilot.observability.failure import classify_failure
from opspilot.observability.metrics import MetricsRegistry
from opspilot.observability.redact import Redactor
from opspilot.observability.tracing import (
    Tracer,
    TraceSpan,
    current_trace_id,
    current_tracer,
    record_span,
    span_scope,
    trace_scope,
)

__all__ = [
    "MetricsRegistry",
    "Redactor",
    "TraceSpan",
    "Tracer",
    "classify_failure",
    "current_trace_id",
    "current_tracer",
    "record_span",
    "span_scope",
    "trace_scope",
]
