"""Unit tests for ToolSpec validation (docs/测试文档/01 TM-UT-18)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from opspilot.tools.spec import ToolSpec, ToolValidationError
from tests.mocks import query_tool_spec

VALID_ARGS: dict[str, object] = {
    "query": "up",
    "start": "2026-12-13T08:00:00Z",
    "end": "2026-12-13T08:05:00Z",
}


def test_tool_spec_requires_closed_args_schema() -> None:
    open_schema: dict[str, object] = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }
    with pytest.raises(ValidationError):
        ToolSpec(
            name="prom_query",
            description="open schema",
            args_schema=open_schema,
        )


def test_tool_spec_validate_args_applies_defaults() -> None:
    validated = query_tool_spec().validate_args(VALID_ARGS)

    assert validated == {**VALID_ARGS, "step": "60s"}


def test_tool_spec_rejects_extra_fields() -> None:
    with pytest.raises(ToolValidationError) as excinfo:
        query_tool_spec().validate_args({**VALID_ARGS, "tenant": "other"})

    assert "tenant" in str(excinfo.value)


def test_tool_spec_rejects_wrong_type_and_missing_required() -> None:
    with pytest.raises(ToolValidationError):
        query_tool_spec().validate_args({**VALID_ARGS, "query": 123})

    with pytest.raises(ToolValidationError):
        query_tool_spec().validate_args({"query": "up", "start": VALID_ARGS["start"]})


def test_tool_spec_rejects_non_object_args() -> None:
    with pytest.raises(ToolValidationError):
        query_tool_spec().validate_args(["up"])


def test_write_tool_requires_elevated_risk_and_sandbox() -> None:
    write_schema: dict[str, object] = {
        "type": "object",
        "properties": {"service": {"type": "string"}},
        "required": ["service"],
        "additionalProperties": False,
    }
    with pytest.raises(ValidationError):
        ToolSpec(
            name="restart_service",
            description="restart",
            args_schema=write_schema,
            side_effect="write",
        )
    with pytest.raises(ValidationError):
        ToolSpec(
            name="restart_service",
            description="restart",
            args_schema=write_schema,
            side_effect="write",
            risk="L1",
            sandbox=False,
        )

    spec = ToolSpec(
        name="restart_service",
        description="restart",
        args_schema=write_schema,
        side_effect="write",
        risk="L1",
        sandbox=True,
        idempotent=False,
    )
    assert spec.sandbox is True
    assert spec.risk == "L1"
