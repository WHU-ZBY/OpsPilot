"""Prometheus read-only adapter backed by the mcp-prometheus MCP server."""

from __future__ import annotations

from collections.abc import Mapping

from opspilot.tools.mcp_client import MCPToolClient
from opspilot.tools.spec import ToolExecutionError


class PrometheusMCPAdapter:
    """Implements MetricsSource over mcp-prometheus tools (interface 03 §3)."""

    def __init__(self, client: MCPToolClient) -> None:
        self._client = client

    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        step: str = "60s",
    ) -> dict[str, object]:
        return await self._call(
            "prom_query_range",
            {"query": query, "start": start, "end": end, "step": step},
        )

    async def query(self, query: str) -> dict[str, object]:
        return await self._call("prom_query", {"query": query})

    async def labels(self) -> dict[str, object]:
        return await self._call("prom_labels", {})

    async def series(self, match: str) -> dict[str, object]:
        return await self._call("prom_series", {"match": match})

    async def _call(self, tool: str, args: Mapping[str, object]) -> dict[str, object]:
        result = await self._client.call_tool(tool, args)
        if not result.ok:
            raise ToolExecutionError(result.error or f"MCP tool {tool} failed")
        return result.data
