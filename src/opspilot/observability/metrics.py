"""In-process Prometheus-compatible metrics with OTel gen_ai.* naming (design 12 App. A)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from opspilot.observability.tracing import TraceSpan

_DEFAULT_BUCKETS: tuple[float, ...] = (0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0)

_LABEL_ESCAPE = str.maketrans({"\\": "\\\\", "\n": "\\n", '"': '\\"'})


def _label_key(labels: Mapping[str, str] | None) -> tuple[tuple[str, str], ...]:
    if not labels:
        return ()
    return tuple(sorted((str(key), str(value)) for key, value in labels.items()))


def _format_metric(name: str) -> str:
    return name.replace(".", "_").replace("-", "_")


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    inner = ",".join(
        f'{key}="{value.translate(_LABEL_ESCAPE)}"' for key, value in labels
    )
    return "{" + inner + "}"


class MetricsRegistry:
    """Counter/histogram registry; meters are fed automatically from recorded spans."""

    def __init__(self, *, buckets: Iterable[float] = _DEFAULT_BUCKETS) -> None:
        self._buckets = tuple(sorted(buckets))
        self._counters: dict[str, dict[tuple[tuple[str, str], ...], float]] = defaultdict(
            dict
        )
        self._histograms: dict[str, dict[tuple[tuple[str, str], ...], list[float]]] = (
            defaultdict(dict)
        )

    def inc(
        self,
        name: str,
        labels: Mapping[str, str] | None = None,
        value: float = 1.0,
    ) -> None:
        key = _label_key(labels)
        bucket = self._counters[name]
        bucket[key] = bucket.get(key, 0.0) + value

    def observe(
        self,
        name: str,
        value: float,
        labels: Mapping[str, str] | None = None,
    ) -> None:
        key = _label_key(labels)
        bucket = self._histograms[name]
        bucket.setdefault(key, []).append(float(value))

    def counter_value(
        self,
        name: str,
        labels: Mapping[str, str] | None = None,
    ) -> float:
        return self._counters.get(name, {}).get(_label_key(labels), 0.0)

    def histogram_values(
        self,
        name: str,
        labels: Mapping[str, str] | None = None,
    ) -> list[float]:
        return list(self._histograms.get(name, {}).get(_label_key(labels), []))

    def observe_span(self, span: TraceSpan) -> None:
        self.inc("ops_trace_spans_total", {"kind": span.kind, "status": span.status})
        duration_s = max(0.0, span.duration_ms / 1000.0)
        if span.kind == "model":
            tier = str(span.attrs.get("ops.tier", "unknown"))
            model = str(span.attrs.get("gen_ai.request.model", "unknown"))
            self.inc(
                "ops_model_calls_total",
                {"status": span.status, "tier": tier},
            )
            self.observe(
                "gen_ai_client_operation_duration_seconds",
                duration_s,
                {"model": model, "tier": tier},
            )
            tokens = span.attrs.get("gen_ai.usage.total_tokens")
            if isinstance(tokens, int | float) and tokens > 0:
                self.inc(
                    "gen_ai_client_inference_usage_total_tokens",
                    {"model": model, "tier": tier},
                    float(tokens),
                )
                self.inc(
                    "ops_incident_tokens_total",
                    {"model": model},
                    float(tokens),
                )
        elif span.kind == "tool":
            tool = str(span.attrs.get("ops.tool", span.name))
            self.inc("ops_tool_calls_total", {"status": span.status, "tool": tool})
            self.observe(
                "gen_ai_execute_tool_duration_seconds",
                duration_s,
                {"tool": tool},
            )
        elif span.kind == "approval":
            pending_age = span.attrs.get("ops.hitl.pending_age_s")
            if isinstance(pending_age, int | float):
                self.observe("ops_hitl_pending_age_seconds", float(pending_age))
                self.observe("ops_hitl_pending_age", float(pending_age))
            decision = span.attrs.get("ops.approval.decision")
            if isinstance(decision, str) and decision:
                self.inc("ops_approval_decisions_total", {"decision": decision})
        elif span.kind == "retrieval":
            self.observe("ops_rag_retrieval_duration_seconds", duration_s)
            self.inc("ops_rag_retrievals_total", {"status": span.status})

    def render_prometheus(self) -> str:
        lines: list[str] = []
        for name in sorted(self._counters):
            metric = _format_metric(name)
            lines.append(f"# TYPE {metric} counter")
            for labels, value in sorted(self._counters[name].items()):
                lines.append(f"{metric}{_format_labels(labels)} {value}")
        for name in sorted(self._histograms):
            metric = _format_metric(name)
            lines.append(f"# TYPE {metric} histogram")
            for labels, values in sorted(self._histograms[name].items()):
                for bound in self._buckets:
                    count = sum(1 for value in values if value <= bound)
                    bucket_labels = (*labels, ("le", _format_bound(bound)))
                    lines.append(
                        f"{metric}_bucket{_format_labels(bucket_labels)} {count}"
                    )
                inf_bucket = (*labels, ("le", "+Inf"))
                lines.append(f"{metric}_bucket{_format_labels(inf_bucket)} {len(values)}")
                lines.append(f"{metric}_sum{_format_labels(labels)} {sum(values)}")
                lines.append(f"{metric}_count{_format_labels(labels)} {len(values)}")
        return "\n".join(lines) + ("\n" if lines else "")


def _format_bound(value: float) -> str:
    if value == int(value):
        return str(int(value))
    return str(value)


__all__ = ["MetricsRegistry"]
