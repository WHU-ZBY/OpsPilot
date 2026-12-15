"""Integration test: real MCP stdio round trip against the mcp-prometheus helper."""

from __future__ import annotations

import sys
from pathlib import Path

from opspilot.tools.mcp_client import MCPClient, stdio_session_factory
from opspilot.tools.readonly import (
    InMemoryTopology,
    LokiAdapter,
    PrometheusMCPAdapter,
    ReadonlySources,
    StaticGitHistory,
    build_readonly_registry,
)

SERVER = Path(__file__).resolve().parents[1] / "helpers" / "mcp_prometheus_server.py"


def _client() -> MCPClient:
    return MCPClient(stdio_session_factory(sys.executable, [str(SERVER)]))


async def test_mcp_client_round_trips_prometheus_tools_over_stdio() -> None:
    client = _client()

    tools = await client.list_tools()
    names = {tool.name for tool in tools}

    assert {"prom_query_range", "prom_query", "prom_labels", "prom_series"} <= names

    result = await client.call_tool(
        "prom_query_range",
        {
            "query": "up",
            "start": "2026-12-13T08:00:00Z",
            "end": "2026-12-13T08:05:00Z",
        },
    )

    assert result.ok is True
    assert result.error is None
    assert result.data["query"] == "up"
    assert result.data["step"] == "60s"
    series = result.data["series"]
    assert isinstance(series, list)
    assert len(series) == 1


async def test_mcp_client_maps_tool_error_to_result() -> None:
    client = _client()
    result = await client.call_tool("prom_fail", {})

    assert result.ok is False
    assert result.data == {}
    assert result.error is not None
    assert "prom_fail" in result.error


async def test_mcp_prometheus_tools_invoke_through_readonly_registry() -> None:
    registry = build_readonly_registry(
        ReadonlySources(
            metrics=PrometheusMCPAdapter(_client()),
            logs=LokiAdapter("http://127.0.0.1:9"),
            topology=InMemoryTopology(),
            git=StaticGitHistory(),
        )
    )
    result = await registry.invoke(
        "prom_query_range",
        {
            "query": "up",
            "start": "2026-12-13T08:00:00Z",
            "end": "2026-12-13T08:05:00Z",
        },
        call_id="c-mcp",
        trace_id="t-mcp",
    )

    assert result.ok is True
    assert result.call_id == "c-mcp"
    assert result.result["query"] == "up"
    assert result.result["step"] == "60s"
