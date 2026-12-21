"""Read-only tool catalog: ToolSpecs and registry assembly for the four sources."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from opspilot.auditor import AuditLogger
from opspilot.settings import Settings, get_settings
from opspilot.tools.mcp_client import MCPClient, stdio_session_factory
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
from opspilot.tools.registry import ToolHandler, ToolRegistry
from opspilot.tools.spec import ToolExecutionError, ToolSpec


@dataclass(frozen=True)
class ReadonlySources:
    """Injected read-only capabilities consumed by the readonly registry builder."""

    metrics: MetricsSource
    logs: LogsSource
    topology: TopologySource
    git: GitSource


PROM_QUERY = ToolSpec(
    name="prom_query",
    description="Prometheus 即时查询",
    args_schema={
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    },
)

PROM_QUERY_RANGE = ToolSpec(
    name="prom_query_range",
    description="查询 Prometheus 指标时间序列",
    args_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "start": {"type": "string", "format": "date-time"},
            "end": {"type": "string", "format": "date-time"},
            "step": {"type": "string", "default": "60s"},
        },
        "required": ["query", "start", "end"],
        "additionalProperties": False,
    },
)

PROM_LABELS = ToolSpec(
    name="prom_labels",
    description="列出 Prometheus 标签",
    args_schema={
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
)

PROM_SERIES = ToolSpec(
    name="prom_series",
    description="列出 Prometheus 时间序列",
    args_schema={
        "type": "object",
        "properties": {"match": {"type": "string"}},
        "required": ["match"],
        "additionalProperties": False,
    },
)

LOKI_QUERY_RANGE = ToolSpec(
    name="loki_query_range",
    description="查询 Loki 日志区间",
    args_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "start": {"type": "string", "format": "date-time"},
            "end": {"type": "string", "format": "date-time"},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
                "default": 100,
            },
        },
        "required": ["query", "start", "end"],
        "additionalProperties": False,
    },
)

TOPOLOGY_LOOKUP = ToolSpec(
    name="topology_lookup",
    description="查询服务拓扑依赖",
    args_schema={
        "type": "object",
        "properties": {"service": {"type": "string"}},
        "required": ["service"],
        "additionalProperties": False,
    },
)

GIT_RECENT_CHANGES = ToolSpec(
    name="git_recent_changes",
    description="查询服务近期变更",
    args_schema={
        "type": "object",
        "properties": {
            "service": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
        },
        "required": ["service"],
        "additionalProperties": False,
    },
)


def build_readonly_registry(
    sources: ReadonlySources,
    *,
    audit: AuditLogger | None = None,
) -> ToolRegistry:
    """Register all read-only tools (MCP prometheus + native loki/topology/git)."""
    registry = ToolRegistry(audit=audit)
    registry.register(PROM_QUERY, _prom_query_handler(sources.metrics), source="metric")
    registry.register(
        PROM_QUERY_RANGE,
        _prom_query_range_handler(sources.metrics),
        source="metric",
    )
    registry.register(PROM_LABELS, _prom_labels_handler(sources.metrics), source="metric")
    registry.register(PROM_SERIES, _prom_series_handler(sources.metrics), source="metric")
    registry.register(
        LOKI_QUERY_RANGE,
        _loki_query_range_handler(sources.logs),
        source="log",
    )
    registry.register(
        TOPOLOGY_LOOKUP,
        _topology_lookup_handler(sources.topology),
        source="topology",
    )
    registry.register(
        GIT_RECENT_CHANGES,
        _git_recent_changes_handler(sources.git),
        source="git",
    )
    return registry


def default_readonly_sources(settings: Settings | None = None) -> ReadonlySources:
    """Build production adapters from Settings (MCP stdio client + native HTTP)."""
    cfg = settings if settings is not None else get_settings()
    client = MCPClient(
        stdio_session_factory(cfg.mcp_prometheus_command, cfg.mcp_prometheus_args)
    )
    return ReadonlySources(
        metrics=PrometheusMCPAdapter(client),
        logs=LokiAdapter(cfg.loki_url),
        topology=InMemoryTopology(),
        git=StaticGitHistory(),
    )


def _prom_query_handler(metrics: MetricsSource) -> ToolHandler:
    async def handler(args: dict[str, object]) -> dict[str, object]:
        return await metrics.query(_as_str(args, "query"))

    return handler


def _prom_query_range_handler(metrics: MetricsSource) -> ToolHandler:
    async def handler(args: dict[str, object]) -> dict[str, object]:
        return await metrics.query_range(
            query=_as_str(args, "query"),
            start=_as_str(args, "start"),
            end=_as_str(args, "end"),
            step=_as_str(args, "step"),
        )

    return handler


def _prom_labels_handler(metrics: MetricsSource) -> ToolHandler:
    async def handler(args: dict[str, object]) -> dict[str, object]:
        del args
        return await metrics.labels()

    return handler


def _prom_series_handler(metrics: MetricsSource) -> ToolHandler:
    async def handler(args: dict[str, object]) -> dict[str, object]:
        return await metrics.series(_as_str(args, "match"))

    return handler


def _loki_query_range_handler(logs: LogsSource) -> ToolHandler:
    async def handler(args: dict[str, object]) -> dict[str, object]:
        return await logs.query_range(
            query=_as_str(args, "query"),
            start=_as_str(args, "start"),
            end=_as_str(args, "end"),
            limit=_as_int(args, "limit"),
        )

    return handler


def _topology_lookup_handler(topology: TopologySource) -> ToolHandler:
    async def handler(args: dict[str, object]) -> dict[str, object]:
        return await topology.lookup(_as_str(args, "service"))

    return handler


def _git_recent_changes_handler(git: GitSource) -> ToolHandler:
    async def handler(args: dict[str, object]) -> dict[str, object]:
        return await git.recent_changes(
            _as_str(args, "service"),
            limit=_as_int(args, "limit"),
        )

    return handler


def _as_str(args: Mapping[str, object], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str):
        raise ToolExecutionError(f"argument {key!r} must be a string")
    return value


def _as_int(args: Mapping[str, object], key: str) -> int:
    value = args.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolExecutionError(f"argument {key!r} must be an integer")
    return value


__all__ = [
    "GIT_RECENT_CHANGES",
    "LOKI_QUERY_RANGE",
    "PROM_LABELS",
    "PROM_QUERY",
    "PROM_QUERY_RANGE",
    "PROM_SERIES",
    "TOPOLOGY_LOOKUP",
    "ReadonlySources",
    "build_readonly_registry",
    "default_readonly_sources",
]
