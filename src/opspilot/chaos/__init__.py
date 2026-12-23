"""Fault injection + rollback over the deterministic mock runtime (sandbox, FR-12)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from opspilot.chaos.catalog import FaultSpec, fault_by_id
from opspilot.demo.mock_runtime import (
    LOKI_QUERY_ARGS,
    PROM_QUERY_ARGS,
    DeterministicChat,
    FakeLogsSource,
    FakeMetricsSource,
    MockRuntime,
    build_mock_graph,
    decision_completion,
    diagnosis_from_prompt,
    plan_completion,
    seeded_rag_store,
)
from opspilot.executor.sandbox import ServiceState
from opspilot.models import AlertEvent, Severity


def script_for_fault(spec: FaultSpec) -> DeterministicChat:
    action = spec.expected_action
    return DeterministicChat(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                ),
                decision_completion("finish", sufficient=True, model="m-logs"),
            ],
            "m-triage": [
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-triage",
                ),
                decision_completion("finish", sufficient=True, model="m-triage"),
            ],
            "m-diagnose": [
                diagnosis_from_prompt(
                    statement=spec.ground_truth_root_cause,
                    confidence=0.92,
                )
            ],
            "m-plan": [
                plan_completion(
                    action_id=action.action_id,
                    params=action.params,
                    risk_level=action.risk_level,
                    model="m-plan",
                )
            ],
        }
    )


def logs_payload_for(spec: FaultSpec) -> dict[str, object]:
    return {
        "streams": [
            {
                "stream": {"app": spec.service},
                "values": [
                    [
                        "2026-12-24T08:00:00Z",
                        spec.log_line,
                    ]
                ],
            }
        ]
    }


def metrics_payload_for(spec: FaultSpec) -> dict[str, object]:
    return {
        "series": [
            {
                "metric": {"__name__": spec.metric_name, "service": spec.service},
                "values": [[1734076800, str(spec.metric_value)]],
            }
        ]
    }


def cluster_services_for(spec: FaultSpec) -> dict[str, ServiceState]:
    return {
        spec.service: ServiceState(healthy=spec.cluster_healthy),
        "db": ServiceState(healthy=True),
    }


def rag_store_for(spec: FaultSpec) -> Any:
    content = (
        f"{spec.ground_truth_root_cause}. remediation runbook: "
        f"{spec.expected_action.action_id} in {spec.service}"
    )
    return seeded_rag_store(
        content,
        chunk_id=f"pb-{spec.fault_id.lower()}-c1",
        playbook_id=f"pb-{spec.fault_id.lower()}",
        service=spec.service,
    )


def alert_event_for(spec: FaultSpec, *, event_id: str | None = None) -> AlertEvent:
    alert = spec.alert
    labels_raw = alert.get("labels")
    labels = (
        {str(key): str(value) for key, value in labels_raw.items()}
        if isinstance(labels_raw, Mapping)
        else {}
    )
    return AlertEvent(
        event_id=event_id if event_id is not None else f"evt-chaos-{spec.fault_id.lower()}",
        source="chaos-sandbox",
        service=spec.service,
        metric=str(alert.get("metric", spec.metric_name)),
        severity=cast(Severity, str(alert.get("severity", "critical"))),
        status="firing",
        labels=labels,
        summary=str(alert.get("summary", f"{spec.fault_id} {spec.name}")),
        starts_at=datetime.now(UTC).replace(microsecond=0),
    )


@dataclass
class FaultInjection:
    """Applies a fault to a deterministic MockRuntime and can roll it back."""

    spec: FaultSpec
    runtime: MockRuntime
    _injected: bool = False

    def inject(self) -> None:
        self.runtime.logs.payload = logs_payload_for(self.spec)
        self.runtime.metrics.payload = metrics_payload_for(self.spec)
        self.runtime.executor.sandbox.cluster.services = cluster_services_for(self.spec)
        self._injected = True

    def rollback(self) -> None:
        self.runtime.logs.payload = {
            "streams": [
                {
                    "stream": {"app": "svc-a"},
                    "values": [["2026-12-13T08:00:00Z", "OutOfMemoryError"]],
                }
            ]
        }
        self.runtime.metrics.payload = {
            "series": [
                {
                    "metric": {
                        "__name__": "container_memory_usage_bytes",
                        "service": "svc-a",
                    },
                    "values": [[1734076800, "734003200"]],
                }
            ]
        }
        self.runtime.executor.sandbox.cluster.services = {
            self.spec.service: ServiceState(healthy=True),
            "db": ServiceState(healthy=True),
        }
        self._injected = False


def build_fault_runtime(spec: FaultSpec) -> FaultInjection:
    """Build an isolated mock runtime pre-wired with this fault's signals and script."""
    logs = FakeLogsSource(payload=logs_payload_for(spec))
    metrics = FakeMetricsSource(payload=metrics_payload_for(spec))
    allowed_services = [spec.service]
    runtime = build_mock_graph(
        script_for_fault(spec),
        logs=logs,
        metrics=metrics,
        rag_store=rag_store_for(spec),
        services=cluster_services_for(spec),
        allowed_services=allowed_services,
        allowed_namespaces=("prod",),
        topology_dependencies={spec.service: ["db"]},
    )
    return FaultInjection(spec=spec, runtime=runtime, _injected=True)


def inject_fault(fault_id: str) -> FaultInjection:
    return build_fault_runtime(fault_by_id(fault_id))


__all__ = [
    "FaultInjection",
    "alert_event_for",
    "build_fault_runtime",
    "cluster_services_for",
    "inject_fault",
    "logs_payload_for",
    "metrics_payload_for",
    "rag_store_for",
    "script_for_fault",
]
