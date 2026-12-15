"""Unit tests for ToolRegistry: guarded invocation, timeout and failure isolation."""

from __future__ import annotations

import asyncio

import pytest

from opspilot.tools.registry import ToolRegistry
from opspilot.tools.spec import ToolExecutionError, ToolResult
from tests.mocks import query_tool_spec

VALID_ARGS: dict[str, object] = {
    "query": "up",
    "start": "2026-12-13T08:00:00Z",
    "end": "2026-12-13T08:05:00Z",
}


async def test_registry_invokes_registered_tool_with_validated_args() -> None:
    registry = ToolRegistry()
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> dict[str, object]:
        calls.append(args)
        return {"series": []}

    registry.register(query_tool_spec(), handler, source="metric")

    result = await registry.invoke(
        "prom_query_range", VALID_ARGS, call_id="c-17", trace_id="trace-1"
    )

    assert isinstance(result, ToolResult)
    assert result.call_id == "c-17"
    assert result.ok is True
    assert result.degraded is False
    assert result.result == {"series": []}
    assert result.error is None
    assert result.latency_ms >= 0
    assert calls == [{**VALID_ARGS, "step": "60s"}]


async def test_registry_isolates_tool_timeout_as_degraded_and_continues() -> None:
    registry = ToolRegistry()

    async def slow(args: dict[str, object]) -> dict[str, object]:
        await asyncio.sleep(5)
        return {"series": []}

    async def fast(args: dict[str, object]) -> dict[str, object]:
        return {"ok": True}

    registry.register(query_tool_spec(name="slow_tool", timeout_ms=10), slow, source="metric")
    registry.register(query_tool_spec(name="fast_tool", timeout_ms=1000), fast, source="metric")

    timed_out = await registry.invoke("slow_tool", VALID_ARGS, call_id="c-1", trace_id="t-1")

    assert timed_out.ok is False
    assert timed_out.degraded is True
    assert timed_out.result == {}
    assert timed_out.error is not None
    assert timed_out.error.code == "ERR_INVEST"
    assert "timeout" in timed_out.error.message

    continued = await registry.invoke("fast_tool", VALID_ARGS, call_id="c-2", trace_id="t-1")

    assert continued.ok is True
    assert continued.result == {"ok": True}


async def test_registry_isolates_tool_exception_as_degraded() -> None:
    registry = ToolRegistry()

    async def boom(args: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("prometheus down")

    registry.register(query_tool_spec(), boom, source="metric")

    result = await registry.invoke("prom_query_range", VALID_ARGS)

    assert result.ok is False
    assert result.degraded is True
    assert result.result == {}
    assert result.error is not None
    assert result.error.code == "ERR_INVEST"
    assert "prometheus down" in result.error.message


async def test_registry_maps_tool_execution_error_code() -> None:
    registry = ToolRegistry()

    async def limited(args: dict[str, object]) -> dict[str, object]:
        raise ToolExecutionError("rate limited", code="ERR_RATE_LIMIT")

    registry.register(query_tool_spec(), limited, source="metric")

    result = await registry.invoke("prom_query_range", VALID_ARGS)

    assert result.ok is False
    assert result.degraded is True
    assert result.error is not None
    assert result.error.code == "ERR_RATE_LIMIT"


async def test_registry_rejects_policy_violation_without_degrading_source() -> None:
    registry = ToolRegistry()
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> dict[str, object]:
        calls.append(args)
        return {}

    registry.register(query_tool_spec(), handler, source="metric")

    unknown = await registry.invoke("delete_pod", VALID_ARGS, call_id="c-9")
    assert unknown.ok is False
    assert unknown.degraded is False
    assert unknown.error is not None
    assert unknown.error.code == "SEC_DEPUTY"

    extra = await registry.invoke(
        "prom_query_range", {**VALID_ARGS, "tenant": "x"}, call_id="c-10"
    )
    assert extra.ok is False
    assert extra.degraded is False
    assert extra.error is not None
    assert extra.error.code == "SEC_DEPUTY"
    assert calls == []


async def test_registry_tracks_tool_sources() -> None:
    registry = ToolRegistry()

    async def handler(args: dict[str, object]) -> dict[str, object]:
        return {}

    registry.register(query_tool_spec(name="prom_query_range"), handler, source="metric")
    registry.register(query_tool_spec(name="loki_query_range"), handler, source="log")

    assert [spec.name for spec in registry.tool_specs()] == [
        "prom_query_range",
        "loki_query_range",
    ]
    assert [spec.name for spec in registry.tool_specs(source="log")] == ["loki_query_range"]
    assert registry.source_of("prom_query_range") == "metric"


async def test_registry_rejects_duplicate_registration() -> None:
    registry = ToolRegistry()

    async def handler(args: dict[str, object]) -> dict[str, object]:
        return {}

    registry.register(query_tool_spec(), handler, source="metric")

    with pytest.raises(ValueError):
        registry.register(query_tool_spec(), handler, source="metric")
