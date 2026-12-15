"""Unit tests for read-only source adapters and readonly registry assembly."""

from __future__ import annotations

from collections.abc import Mapping

import httpx
import pytest
import respx

from opspilot.tools.mcp_client import MCPToolResult
from opspilot.tools.readonly import ReadonlySources, build_readonly_registry
from opspilot.tools.readonly.git import StaticGitHistory
from opspilot.tools.readonly.loki import LokiAdapter
from opspilot.tools.readonly.prometheus import PrometheusMCPAdapter
from opspilot.tools.readonly.protocols import (
    GitSource,
    LogsSource,
    MetricsSource,
    TopologySource,
)
from opspilot.tools.readonly.topology import InMemoryTopology
from opspilot.tools.spec import ToolExecutionError

QUERY_ARGS: dict[str, object] = {
    "query": "up",
    "start": "2026-12-13T08:00:00Z",
    "end": "2026-12-13T08:05:00Z",
}


class FakeMCPToolClient:
    def __init__(self, result: MCPToolResult) -> None:
        self._result = result
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, object] | None = None,
    ) -> MCPToolResult:
        self.calls.append((name, dict(arguments or {})))
        return self._result


class FakeLogs:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        limit: int = 100,
    ) -> dict[str, object]:
        self.calls.append({"query": query, "start": start, "end": end, "limit": limit})
        return {"streams": []}


class FailingLogs:
    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        limit: int = 100,
    ) -> dict[str, object]:
        raise ToolExecutionError("loki down")


async def test_prometheus_adapter_calls_mcp_prometheus_tools() -> None:
    client = FakeMCPToolClient(MCPToolResult(ok=True, data={"series": []}))
    metrics: MetricsSource = PrometheusMCPAdapter(client)

    data = await metrics.query_range(
        "up",
        "2026-12-13T08:00:00Z",
        "2026-12-13T08:05:00Z",
    )

    assert data == {"series": []}
    assert client.calls == [
        (
            "prom_query_range",
            {
                "query": "up",
                "start": "2026-12-13T08:00:00Z",
                "end": "2026-12-13T08:05:00Z",
                "step": "60s",
            },
        )
    ]


async def test_prometheus_adapter_maps_all_mcp_tools() -> None:
    client = FakeMCPToolClient(MCPToolResult(ok=True, data={"ok": True}))
    adapter = PrometheusMCPAdapter(client)

    await adapter.query("up")
    await adapter.labels()
    await adapter.series('up{service="svc-a"}')

    assert [name for name, _ in client.calls] == ["prom_query", "prom_labels", "prom_series"]
    assert client.calls[1][1] == {}


async def test_prometheus_adapter_raises_on_mcp_error() -> None:
    client = FakeMCPToolClient(MCPToolResult(ok=False, data={}, error="risk limited"))
    adapter = PrometheusMCPAdapter(client)

    with pytest.raises(ToolExecutionError, match="risk limited"):
        await adapter.query("up")


@respx.mock
async def test_loki_adapter_replays_query_range_with_respx() -> None:
    payload = {"status": "success", "data": {"resultType": "streams", "result": []}}
    route = respx.get("http://loki.test/loki/api/v1/query_range").mock(
        return_value=httpx.Response(200, json=payload)
    )
    logs: LogsSource = LokiAdapter("http://loki.test/", timeout_s=2.0)

    data = await logs.query_range(
        '{app="svc-a"} |= "OOM"',
        "2026-12-13T08:00:00Z",
        "2026-12-13T08:05:00Z",
        limit=50,
    )

    assert data == payload
    assert route.call_count == 1
    request = route.calls[0].request
    assert request.url.params["query"] == '{app="svc-a"} |= "OOM"'
    assert request.url.params["limit"] == "50"


@respx.mock
async def test_loki_adapter_raises_on_http_error() -> None:
    respx.get("http://loki.test/loki/api/v1/query_range").mock(
        return_value=httpx.Response(503, json={"message": "unavailable"})
    )
    logs = LokiAdapter("http://loki.test")

    with pytest.raises(ToolExecutionError, match="loki query failed"):
        await logs.query_range("{}", "s", "e")


async def test_in_memory_topology_lookup() -> None:
    topology: TopologySource = InMemoryTopology(
        {"svc-a": ["db", "cache"], "gateway": ["svc-a"]}
    )

    result = await topology.lookup("svc-a")
    missing = await topology.lookup("unknown")

    assert result == {
        "service": "svc-a",
        "dependencies": ["db", "cache"],
        "dependents": ["gateway"],
    }
    assert missing == {"service": "unknown", "dependencies": [], "dependents": []}


async def test_static_git_history_respects_limit() -> None:
    git: GitSource = StaticGitHistory(
        {
            "svc-a": [
                {"commit": "abc", "message": "deploy"},
                {"commit": "def", "message": "config"},
            ]
        }
    )

    result = await git.recent_changes("svc-a", limit=1)

    assert result == {
        "service": "svc-a",
        "changes": [{"commit": "abc", "message": "deploy"}],
    }


async def test_build_readonly_registry_registers_mcp_and_native_tools() -> None:
    metrics_client = FakeMCPToolClient(MCPToolResult(ok=True, data={"series": []}))
    logs = FakeLogs()
    registry = build_readonly_registry(
        ReadonlySources(
            metrics=PrometheusMCPAdapter(metrics_client),
            logs=logs,
            topology=InMemoryTopology({"svc-a": ["db"]}),
            git=StaticGitHistory(),
        )
    )

    names = {spec.name for spec in registry.tool_specs()}
    assert {
        "prom_query",
        "prom_query_range",
        "prom_labels",
        "prom_series",
        "loki_query_range",
        "topology_lookup",
        "git_recent_changes",
    } <= names
    assert registry.source_of("prom_query_range") == "metric"
    assert registry.source_of("loki_query_range") == "log"
    assert registry.source_of("topology_lookup") == "topology"
    assert registry.source_of("git_recent_changes") == "git"

    prom = await registry.invoke("prom_query_range", QUERY_ARGS, call_id="c-1")
    assert prom.ok is True
    assert prom.result == {"series": []}
    assert metrics_client.calls[0][0] == "prom_query_range"
    assert metrics_client.calls[0][1]["step"] == "60s"

    loki = await registry.invoke(
        "loki_query_range",
        {
            "query": '{app="svc-a"} |= "OOM"',
            "start": "2026-12-13T08:00:00Z",
            "end": "2026-12-13T08:05:00Z",
        },
        call_id="c-2",
    )
    assert loki.ok is True
    assert logs.calls == [
        {
            "query": '{app="svc-a"} |= "OOM"',
            "start": "2026-12-13T08:00:00Z",
            "end": "2026-12-13T08:05:00Z",
            "limit": 100,
        }
    ]

    topo = await registry.invoke("topology_lookup", {"service": "svc-a"}, call_id="c-3")
    assert topo.ok is True
    assert topo.result["dependencies"] == ["db"]


async def test_readonly_registry_degrades_failed_source_and_keeps_going() -> None:
    metrics_client = FakeMCPToolClient(MCPToolResult(ok=True, data={"series": []}))
    registry = build_readonly_registry(
        ReadonlySources(
            metrics=PrometheusMCPAdapter(metrics_client),
            logs=FailingLogs(),
            topology=InMemoryTopology(),
            git=StaticGitHistory(),
        )
    )

    failed = await registry.invoke(
        "loki_query_range",
        {
            "query": "{}",
            "start": "2026-12-13T08:00:00Z",
            "end": "2026-12-13T08:05:00Z",
        },
        call_id="c-1",
    )

    assert failed.ok is False
    assert failed.degraded is True
    assert failed.result == {}
    assert failed.error is not None
    assert failed.error.code == "ERR_INVEST"

    prom = await registry.invoke("prom_query_range", QUERY_ARGS, call_id="c-2")
    assert prom.ok is True
