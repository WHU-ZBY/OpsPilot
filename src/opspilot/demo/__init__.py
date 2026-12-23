"""Deterministic mock runtime for --mock demos, sandbox fault injection and evaluation."""

from opspilot.demo.mock_runtime import (
    FakeLogsSource,
    FakeMetricsSource,
    MockRuntime,
    build_mock_graph,
    default_mock_script,
    repeat_script,
    seeded_rag_store,
)

__all__ = [
    "FakeLogsSource",
    "FakeMetricsSource",
    "MockRuntime",
    "build_mock_graph",
    "default_mock_script",
    "repeat_script",
    "seeded_rag_store",
]
