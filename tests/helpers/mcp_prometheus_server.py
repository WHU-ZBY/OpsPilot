"""Minimal mcp-prometheus test server driven over stdio by MCP client tests."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

server = MCPServer("mcp-prometheus")


@server.tool(name="prom_query_range")
def prom_query_range(
    query: str,
    start: str,
    end: str,
    step: str = "60s",
) -> dict[str, object]:
    return {
        "series": [
            {
                "metric": {"__name__": query, "service": "svc-a"},
                "values": [[1734076800, "1"]],
            }
        ],
        "query": query,
        "start": start,
        "end": end,
        "step": step,
    }


@server.tool(name="prom_query")
def prom_query(query: str) -> dict[str, object]:
    return {"result": [{"metric": {"__name__": query}, "value": [1734076800, "1"]}]}


@server.tool(name="prom_labels")
def prom_labels() -> dict[str, object]:
    return {"labels": ["job", "service"]}


@server.tool(name="prom_series")
def prom_series(match: str) -> dict[str, object]:
    return {"series": [{"__name__": match}]}


@server.tool(name="prom_fail")
def prom_fail() -> dict[str, object]:
    raise RuntimeError("prometheus unavailable")


if __name__ == "__main__":
    server.run("stdio")
