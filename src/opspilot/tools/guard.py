"""Program-side policy guard: whitelist + closed-schema args validation (SEC_DEPUTY)."""

from __future__ import annotations

from collections.abc import Mapping

from opspilot.tools.spec import ToolSpec, ToolValidationError


class PolicyError(Exception):
    """Confused-deputy / policy rejection (SEC_DEPUTY, interface 00 §4.3)."""

    code = "SEC_DEPUTY"


class ToolGuard:
    """Whitelist and argument gate shared by read-only (T03) and execute (T08) paths."""

    def __init__(self, specs: Mapping[str, ToolSpec] | None = None) -> None:
        self._specs: dict[str, ToolSpec] = dict(specs or {})

    def add(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def authorize(self, tool: str, args: object) -> tuple[ToolSpec, dict[str, object]]:
        spec = self._specs.get(tool)
        if spec is None:
            raise PolicyError(f"tool not whitelisted: {tool}")
        try:
            validated = spec.validate_args(args)
        except ToolValidationError as exc:
            raise PolicyError(f"tool arguments rejected: {exc}") from exc
        return spec, validated
