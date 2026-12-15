"""Unit tests for the MCP client session abstraction."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from opspilot.tools.mcp_client import (
    MCPClient,
    MCPSession,
    MCPToolResult,
    RemoteTool,
)


class FakeSession:
    def __init__(self, tools: list[RemoteTool], result: MCPToolResult) -> None:
        self._tools = tools
        self._result = result
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def list_tools(self) -> list[RemoteTool]:
        return self._tools

    async def call_tool(self, name: str, arguments: Mapping[str, object]) -> MCPToolResult:
        self.calls.append((name, dict(arguments)))
        return self._result


class FakeSessionFactory:
    def __init__(self, session: FakeSession) -> None:
        self._session = session
        self.opened = 0
        self.closed = 0

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[MCPSession]:
        self.opened += 1
        try:
            yield self._session
        finally:
            self.closed += 1


async def test_mcp_client_lists_tools_and_calls_tool() -> None:
    remote = RemoteTool(
        name="prom_query_range",
        description="Range query",
        input_schema={"type": "object"},
    )
    session = FakeSession([remote], MCPToolResult(ok=True, data={"series": []}))
    factory = FakeSessionFactory(session)
    client = MCPClient(factory)

    tools = await client.list_tools()
    result = await client.call_tool("prom_query_range", {"query": "up"})

    assert tools == [remote]
    assert result.ok is True
    assert result.data == {"series": []}
    assert result.error is None
    assert session.calls == [("prom_query_range", {"query": "up"})]
    assert factory.opened == 2
    assert factory.closed == 2


async def test_mcp_client_defaults_missing_arguments_to_empty_mapping() -> None:
    session = FakeSession([], MCPToolResult(ok=True, data={}))
    client = MCPClient(FakeSessionFactory(session))

    await client.call_tool("prom_labels")

    assert session.calls == [("prom_labels", {})]
