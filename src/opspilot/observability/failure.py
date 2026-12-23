"""Failure layering: map failed spans to retrieval/tool/model/runtime (design 12 §4.2)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from opspilot.observability.tracing import TraceSpan

FailureLayer = Literal["retrieval", "tool", "model", "runtime"]

_RETRIEVAL_HINTS = ("retriev", "rag", "recall", "sufficiency", "rerank", "embed", "chunk")
_RUNTIME_HINTS = (
    "state",
    "checkpoint",
    "runtime",
    "err_audit",
    "audit_write",
    "err_gate",
    "graph_stream",
    "duplicate",
    "sequence",
)
_MODEL_HINTS = ("err_llm", "err_struct", "model", "gateway", "structured", "parse")


def _haystack(span: TraceSpan) -> str:
    return " ".join(
        str(item)
        for item in (span.name, span.error, span.attrs.get("error.type"))
        if item is not None
    ).lower()


def classify_failure(spans: Sequence[TraceSpan]) -> FailureLayer | None:
    """Classify a trace's failure layer; returns None when no span failed."""
    errors = [span for span in spans if span.status == "error"]
    if not errors:
        return None
    for span in errors:
        if span.kind == "retrieval":
            return "retrieval"
    for span in errors:
        if span.kind == "tool":
            return "tool"
    for span in errors:
        text = _haystack(span)
        if any(hint in text for hint in _RUNTIME_HINTS):
            return "runtime"
    for span in errors:
        if span.kind == "model":
            return "model"
        text = _haystack(span)
        if any(hint in text for hint in _MODEL_HINTS):
            return "model"
        if any(hint in text for hint in _RETRIEVAL_HINTS):
            return "retrieval"
    return "runtime"


__all__ = ["FailureLayer", "classify_failure"]
