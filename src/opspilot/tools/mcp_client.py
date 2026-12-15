"""Minimal MCP client over stdio with an injectable session seam."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from mcp import ClientSession, StdioServerParameters
from mcp import types as mcp_types
from mcp.client.stdio import stdio_client


@dataclass(frozen=True)
class RemoteTool:
    """Tool descriptor discovered from an MCP server."""

    name: str
    description: str
    input_schema: dict[str, object]


@dataclass(frozen=True)
class MCPToolResult:
    """Normalized MCP tools/call outcome."""

    ok: bool
    data: dict[str, object]
    error: str | None = None


class MCPSession(Protocol):
    """Session seam over a live MCP connection."""

    async def list_tools(self) -> list[RemoteTool]: ...

    async def call_tool(self, name: str, arguments: Mapping[str, object]) -> MCPToolResult: ...


class MCPToolClient(Protocol):
    """Minimal client surface consumed by source adapters."""

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, object] | None = None,
    ) -> MCPToolResult: ...


SessionScope = Callable[[], AbstractAsyncContextManager[MCPSession]]


class MCPClient:
    """Opens one MCP session scope per operation (safe across tasks, no shared state)."""

    def __init__(self, open_session: SessionScope) -> None:
        self._open_session = open_session

    async def list_tools(self) -> list[RemoteTool]:
        async with self._open_session() as session:
            return await session.list_tools()

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, object] | None = None,
    ) -> MCPToolResult:
        async with self._open_session() as session:
            return await session.call_tool(name, arguments if arguments is not None else {})


class _StdioSession:
    def __init__(self, session: ClientSession) -> None:
        self._session = session

    async def list_tools(self) -> list[RemoteTool]:
        result = await self._session.list_tools()
        return [
            RemoteTool(
                name=tool.name,
                description=tool.description or "",
                input_schema=dict(tool.input_schema),
            )
            for tool in result.tools
        ]

    async def call_tool(self, name: str, arguments: Mapping[str, object]) -> MCPToolResult:
        result = await self._session.call_tool(name, dict(arguments))
        if not isinstance(result, mcp_types.CallToolResult):
            return MCPToolResult(
                ok=False,
                data={},
                error=f"unexpected MCP result for {name}",
            )
        if result.is_error:
            message = _joined_text(result.content) or f"MCP tool {name} failed"
            return MCPToolResult(ok=False, data={}, error=message)
        return MCPToolResult(ok=True, data=_extract_payload(result))


def _joined_text(content: Sequence[Any]) -> str:
    texts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            texts.append(text)
    return "\n".join(texts)


def _extract_payload(result: mcp_types.CallToolResult) -> dict[str, object]:
    structured = result.structured_content
    if isinstance(structured, Mapping):
        return {str(key): value for key, value in structured.items()}
    text = _joined_text(result.content)
    if not text:
        return {}
    try:
        parsed: Any = json.loads(text)
    except (ValueError, TypeError):
        return {"text": text}
    if isinstance(parsed, Mapping):
        return {str(key): value for key, value in parsed.items()}
    return {"content": parsed}


def stdio_session_factory(
    command: str,
    args: Sequence[str] = (),
) -> SessionScope:
    """Build a session scope that launches an MCP server over stdio and initializes it."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[MCPSession]:
        params = StdioServerParameters(command=command, args=list(args))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield _StdioSession(session)

    return scope


__all__ = [
    "MCPClient",
    "MCPSession",
    "MCPToolClient",
    "MCPToolResult",
    "RemoteTool",
    "SessionScope",
    "stdio_session_factory",
]
