"""Read-only source adapters and registry assembly (T03)."""

from opspilot.tools.readonly.catalog import (
    GIT_RECENT_CHANGES,
    LOKI_QUERY_RANGE,
    PROM_LABELS,
    PROM_QUERY,
    PROM_QUERY_RANGE,
    PROM_SERIES,
    TOPOLOGY_LOOKUP,
    ReadonlySources,
    build_readonly_registry,
    default_readonly_sources,
)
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

__all__ = [
    "GIT_RECENT_CHANGES",
    "LOKI_QUERY_RANGE",
    "PROM_LABELS",
    "PROM_QUERY",
    "PROM_QUERY_RANGE",
    "PROM_SERIES",
    "TOPOLOGY_LOOKUP",
    "GitSource",
    "InMemoryTopology",
    "LogsSource",
    "LokiAdapter",
    "MetricsSource",
    "PrometheusMCPAdapter",
    "ReadonlySources",
    "StaticGitHistory",
    "TopologySource",
    "build_readonly_registry",
    "default_readonly_sources",
]
