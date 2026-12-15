"""Tool contracts: ToolSpec, closed-schema arg validation, and result envelope (interface 03 §2)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, Self

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import ValidationError as JsonSchemaValidationError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from opspilot.models import RiskLevel

SideEffect = Literal["read", "write"]
DEFAULT_TOOL_ERROR_CODE = "ERR_INVEST"


class ToolExecutionError(Exception):
    """Tool execution failure surfaced by adapters; the registry degrades it (ERR_INVEST)."""

    def __init__(self, message: str, *, code: str = DEFAULT_TOOL_ERROR_CODE) -> None:
        super().__init__(message)
        self.code = code


class ToolValidationError(ValueError):
    """Arguments violate args_schema (additionalProperties=false, types, required)."""


class ToolError(BaseModel):
    """Structured tool error payload (interface 03 §2.2)."""

    code: str
    message: str


class ToolResult(BaseModel):
    """Tool call result envelope (interface 03 §2.2)."""

    call_id: str
    ok: bool
    result: dict[str, object] = Field(default_factory=dict)
    latency_ms: int = 0
    degraded: bool = False
    error: ToolError | None = None


class ToolSpec(BaseModel):
    """Tool contract bound to a closed JSON Schema (interface 03 §2.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_]*$")
    description: str
    args_schema: dict[str, Any]
    result_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    side_effect: SideEffect = "read"
    risk: RiskLevel = "L0"
    timeout_ms: int = Field(default=8000, gt=0)
    sandbox: bool = False
    idempotent: bool = True

    @field_validator("args_schema")
    @classmethod
    def _require_closed_object_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        if schema.get("type") != "object":
            raise ValueError("args_schema must describe a JSON object")
        if schema.get("additionalProperties") is not False:
            raise ValueError("args_schema must set additionalProperties=false")
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            raise ValueError("args_schema.properties must be an object")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError(f"invalid args_schema: {exc.message}") from exc
        return schema

    @model_validator(mode="after")
    def _enforce_write_guardrails(self) -> Self:
        if self.side_effect == "write":
            if self.risk == "L0":
                raise ValueError("write tools must declare risk L1 or L2")
            if not self.sandbox:
                raise ValueError("write tools must set sandbox=true")
        return self

    def validate_args(self, args: object) -> dict[str, object]:
        """Validate args against the closed schema, applying top-level defaults."""
        if args is None:
            raw: dict[str, object] = {}
        elif isinstance(args, Mapping):
            raw = {str(key): value for key, value in args.items()}
        else:
            raise ToolValidationError(f"{self.name}: args must be a JSON object")
        prepared = _apply_defaults(self.args_schema, raw)
        validator = Draft202012Validator(self.args_schema)
        errors = sorted(validator.iter_errors(prepared), key=lambda e: list(e.absolute_path))
        if errors:
            details = "; ".join(_format_error(error) for error in errors)
            raise ToolValidationError(f"{self.name}: {details}")
        return prepared


def _apply_defaults(schema: Mapping[str, Any], args: dict[str, object]) -> dict[str, object]:
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return args
    result = dict(args)
    for key, definition in properties.items():
        if key not in result and isinstance(definition, Mapping) and "default" in definition:
            result[str(key)] = definition["default"]
    return result


def _format_error(error: JsonSchemaValidationError) -> str:
    path = "/".join(str(part) for part in error.absolute_path)
    return f"{path or '<root>'}: {error.message}"
