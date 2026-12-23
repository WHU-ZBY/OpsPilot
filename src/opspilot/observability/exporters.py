"""Span exporters: OTel/OTLP gen_ai mapping, Langfuse (default) and LangSmith (optional)."""

from __future__ import annotations

import base64
import hashlib
import json
import queue
import threading
import time
from collections.abc import Mapping
from datetime import UTC
from typing import Any, Protocol

import httpx

from opspilot.observability.redact import Redactor
from opspilot.observability.tracing import TraceSpan


class AnySink(Protocol):
    def __call__(self, payload: object) -> None: ...


def otel_attributes(span: TraceSpan) -> dict[str, object]:
    attrs: dict[str, object] = dict(span.attrs)
    if span.kind == "model":
        attrs.setdefault("gen_ai.operation.name", "chat")
    elif span.kind == "tool":
        attrs.setdefault("gen_ai.operation.name", "execute_tool")
        if span.error and "error.type" not in attrs:
            attrs["error.type"] = span.name
    elif span.kind == "node":
        attrs.setdefault("gen_ai.operation.name", "invoke_agent")
        attrs.setdefault("gen_ai.agent.name", span.attrs.get("ops.agent.name", span.name))
    return attrs


def _otel_value(value: object) -> dict[str, object]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, list | tuple):
        return {"arrayValue": {"values": [_otel_value(item) for item in value]}}
    if isinstance(value, Mapping):
        return {
            "kvlistValue": {
                "values": [
                    {"key": str(key), "value": _otel_value(item)}
                    for key, item in value.items()
                ]
            }
        }
    return {"stringValue": "" if value is None else str(value)}


def _otel_trace_id(trace_id: str) -> str:
    raw = trace_id[6:] if trace_id.startswith("trace-") else trace_id
    candidate = raw.replace("-", "").lower()
    if len(candidate) == 32 and all(ch in "0123456789abcdef" for ch in candidate):
        return candidate
    return hashlib.sha256(trace_id.encode()).hexdigest()[:32]


def _otel_span_id(span_id: str) -> str:
    candidate = span_id.replace("-", "").lower()
    if len(candidate) == 16 and all(ch in "0123456789abcdef" for ch in candidate):
        return candidate
    return hashlib.sha256(span_id.encode()).hexdigest()[:16]


def to_otel_span(span: TraceSpan) -> dict[str, object]:
    attrs = otel_attributes(span)
    span_kind = 3 if span.kind in {"model", "tool"} else 1
    return {
        "traceId": _otel_trace_id(span.trace_id),
        "spanId": _otel_span_id(span.span_id),
        "parentSpanId": _otel_span_id(span.parent_id) if span.parent_id else "",
        "name": span.name,
        "kind": span_kind,
        "startTimeUnixNano": int(span.start.timestamp() * 1_000_000_000),
        "endTimeUnixNano": int(span.end.timestamp() * 1_000_000_000),
        "attributes": [
            {"key": key, "value": _otel_value(value)}
            for key, value in sorted(attrs.items())
        ],
        "status": {
            "code": 2 if span.status == "error" else 1,
            "message": span.error or "",
        },
    }


def to_langfuse_events(span: TraceSpan) -> list[dict[str, object]]:
    redactor = Redactor()
    attrs: dict[str, object] = dict(redactor.redact(span.attrs))
    input_value = attrs.pop("ops.input", None)
    output_value = attrs.pop("ops.output", None)
    body: dict[str, object] = {
        "id": span.span_id,
        "traceId": span.trace_id,
        "parentObservationId": span.parent_id,
        "name": span.name,
        "startTime": span.start.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "endTime": span.end.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "metadata": {"kind": span.kind, **attrs},
        "level": "ERROR" if span.status == "error" else "DEFAULT",
    }
    if input_value is not None:
        body["input"] = input_value
    if output_value is not None:
        body["output"] = output_value
    if span.error:
        body["statusMessage"] = redactor.redact_text(span.error)
    return [
        {
            "id": f"{span.trace_id}-{span.span_id}",
            "type": "span-create",
            "timestamp": span.end.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "body": body,
        }
    ]


def to_langsmith_run(span: TraceSpan) -> dict[str, object]:
    redactor = Redactor()
    attrs: dict[str, object] = dict(redactor.redact(span.attrs))
    input_value = attrs.pop("ops.input", None)
    output_value = attrs.pop("ops.output", None)
    run_type = "llm" if span.kind == "model" else "tool" if span.kind == "tool" else "chain"
    run: dict[str, object] = {
        "id": span.span_id,
        "trace_id": span.trace_id,
        "parent_run_id": span.parent_id,
        "name": span.name,
        "run_type": run_type,
        "inputs": {"input": input_value} if input_value is not None else {},
        "outputs": {"output": output_value} if output_value is not None else {},
        "start_time": span.start.astimezone(UTC).isoformat(),
        "end_time": span.end.astimezone(UTC).isoformat(),
        "error": redactor.redact_text(span.error) if span.error else None,
        "extra": {"metadata": {"ops.kind": span.kind, **attrs}},
    }
    return run


class InMemoryExporter:
    def __init__(self) -> None:
        self.spans: list[TraceSpan] = []

    def export(self, span: TraceSpan) -> None:
        self.spans.append(span)


class LangfuseExporter:
    def __init__(self, sink: AnySink) -> None:
        self._sink = sink

    def export(self, span: TraceSpan) -> None:
        self._sink(to_langfuse_events(span))


class LangSmithExporter:
    def __init__(self, sink: AnySink) -> None:
        self._sink = sink

    def export(self, span: TraceSpan) -> None:
        self._sink(to_langsmith_run(span))


class OtelSpanExporter:
    def __init__(self, sink: AnySink) -> None:
        self._sink = sink

    def export(self, span: TraceSpan) -> None:
        self._sink({"resourceSpans": [{"scopeSpans": [{"spans": [to_otel_span(span)]}]}]})


class HttpPostSink:
    """Non-blocking JSON POST sink: bounded queue + daemon worker; failures are dropped."""

    def __init__(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout_s: float = 2.0,
        max_queue: int = 1000,
        client: httpx.Client | None = None,
    ) -> None:
        self._url = url
        self._headers = dict(headers or {})
        self._timeout_s = timeout_s
        self._client = client
        self._queue: queue.Queue[object] = queue.Queue(maxsize=max_queue)
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()

    def __call__(self, payload: object) -> None:
        self._ensure_worker()
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            return

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()

    def _run(self) -> None:
        while True:
            payload = self._queue.get()
            try:
                if payload is None:
                    return
                if self._client is not None:
                    self._client.post(self._url, json=payload, headers=self._headers)
                else:
                    httpx.post(
                        self._url,
                        json=payload,
                        headers=self._headers,
                        timeout=self._timeout_s,
                    )
            except Exception:
                continue
            finally:
                self._queue.task_done()

    def flush(self, timeout_s: float = 2.0) -> None:
        deadline = time.monotonic() + timeout_s
        while self._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)

    def close(self) -> None:
        with self._lock:
            worker = self._worker
            self._worker = None
        if worker is None:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        worker.join(timeout=1.0)


class JsonlFileExporter:
    def __init__(self, path: str) -> None:
        self._path = path

    def export(self, span: TraceSpan) -> None:
        with open(self._path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(span.to_dict(), ensure_ascii=False) + "\n")


def build_exporters(settings: Any) -> list[Any]:
    """Build configured exporters; disabled unless credentials/endpoints are set."""
    exporters: list[Any] = []
    langfuse_key = str(getattr(settings, "langfuse_public_key", "") or "")
    langfuse_secret = str(getattr(settings, "langfuse_secret_key", "") or "")
    if langfuse_key and langfuse_secret:
        host = str(getattr(settings, "langfuse_host", "https://cloud.langfuse.com")).rstrip("/")
        token = base64.b64encode(f"{langfuse_key}:{langfuse_secret}".encode()).decode()
        sink = HttpPostSink(
            f"{host}/api/public/ingestion",
            headers={"Authorization": f"Basic {token}"},
        )
        exporters.append(LangfuseExporter(sink))
    langsmith_key = str(getattr(settings, "langsmith_api_key", "") or "")
    if langsmith_key:
        endpoint = str(
            getattr(settings, "langsmith_endpoint", "https://api.smith.langchain.com")
        ).rstrip("/")
        sink = HttpPostSink(
            f"{endpoint}/runs/batch",
            headers={"x-api-key": langsmith_key},
        )
        exporters.append(LangSmithExporter(sink))
    otlp_endpoint = str(getattr(settings, "otlp_endpoint", "") or "")
    if otlp_endpoint:
        exporters.append(OtelSpanExporter(HttpPostSink(otlp_endpoint.rstrip("/") + "/v1/traces")))
    trace_file = str(getattr(settings, "observability_trace_file", "") or "")
    if trace_file:
        exporters.append(JsonlFileExporter(trace_file))
    return exporters


__all__ = [
    "HttpPostSink",
    "InMemoryExporter",
    "JsonlFileExporter",
    "LangSmithExporter",
    "LangfuseExporter",
    "OtelSpanExporter",
    "build_exporters",
    "otel_attributes",
    "to_langfuse_events",
    "to_langsmith_run",
    "to_otel_span",
]
