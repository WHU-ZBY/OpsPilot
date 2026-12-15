"""Unit tests for the tool policy guard (docs/测试文档/01 TM-UT-19)."""

from __future__ import annotations

import pytest

from opspilot.tools.guard import PolicyError, ToolGuard
from tests.mocks import query_tool_spec

VALID_ARGS: dict[str, object] = {
    "query": "up",
    "start": "2026-12-13T08:00:00Z",
    "end": "2026-12-13T08:05:00Z",
}


def test_guard_rejects_tool_not_in_whitelist() -> None:
    guard = ToolGuard({"prom_query_range": query_tool_spec()})

    with pytest.raises(PolicyError) as excinfo:
        guard.authorize("delete_pod", {"query": "up"})

    assert excinfo.value.code == "SEC_DEPUTY"


def test_guard_rejects_unauthorized_extra_param() -> None:
    guard = ToolGuard({"prom_query_range": query_tool_spec()})

    with pytest.raises(PolicyError) as excinfo:
        guard.authorize("prom_query_range", {**VALID_ARGS, "principal": "admin"})

    assert excinfo.value.code == "SEC_DEPUTY"


def test_guard_authorizes_valid_args_and_applies_defaults() -> None:
    guard = ToolGuard({"prom_query_range": query_tool_spec()})

    spec, args = guard.authorize("prom_query_range", VALID_ARGS)

    assert spec.name == "prom_query_range"
    assert args == {**VALID_ARGS, "step": "60s"}
