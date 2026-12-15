"""Tool registry: guarded invocation with timeout and failure isolation."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog

from opspilot.models import SourceType
from opspilot.tools.guard import PolicyError, ToolGuard
from opspilot.tools.spec import (
    DEFAULT_TOOL_ERROR_CODE,
    ToolError,
    ToolExecutionError,
    ToolResult,
    ToolSpec,
)

logger = structlog.get_logger(__name__)

ToolHandler = Callable[[dict[str, object]], Awaitable[dict[str, object]]]


@dataclass(frozen=True)
class _Entry:
    spec: ToolSpec
    source: SourceType
    handler: ToolHandler


class ToolRegistry:
    """Registers whitelisted tools and runs them through the guard with isolation."""

    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}
        self._guard = ToolGuard()

    def register(
        self,
        spec: ToolSpec,
        handler: ToolHandler,
        *,
        source: SourceType,
    ) -> None:
        if spec.name in self._entries:
            raise ValueError(f"duplicate tool registration: {spec.name}")
        self._entries[spec.name] = _Entry(spec=spec, source=source, handler=handler)
        self._guard.add(spec)

    def tool_specs(self, *, source: SourceType | None = None) -> list[ToolSpec]:
        return [
            entry.spec
            for entry in self._entries.values()
            if source is None or entry.source == source
        ]

    def source_of(self, tool: str) -> SourceType:
        return self._entries[tool].source

    async def invoke(
        self,
        tool: str,
        args: object = None,
        *,
        call_id: str | None = None,
        trace_id: str | None = None,
    ) -> ToolResult:
        resolved_call_id = call_id if call_id is not None else f"c-{uuid.uuid4().hex[:8]}"
        started = time.perf_counter()
        try:
            spec, validated = self._guard.authorize(tool, args)
        except PolicyError as exc:
            logger.warning(
                "tool_policy_rejected",
                call_id=resolved_call_id,
                tool=tool,
                trace_id=trace_id,
                code=exc.code,
                error=str(exc),
            )
            return _failure_result(
                resolved_call_id,
                started,
                code=exc.code,
                message=str(exc),
                degraded=False,
            )

        entry = self._entries[tool]
        arg_keys = sorted(validated.keys())
        timeout_s = spec.timeout_ms / 1000
        try:
            payload = await asyncio.wait_for(entry.handler(validated), timeout=timeout_s)
        except TimeoutError:
            logger.warning(
                "tool_timeout",
                call_id=resolved_call_id,
                tool=tool,
                trace_id=trace_id,
                args_keys=arg_keys,
                timeout_ms=spec.timeout_ms,
            )
            return _failure_result(
                resolved_call_id,
                started,
                code=DEFAULT_TOOL_ERROR_CODE,
                message=f"timeout after {spec.timeout_ms}ms",
                degraded=True,
            )
        except ToolExecutionError as exc:
            logger.warning(
                "tool_failed",
                call_id=resolved_call_id,
                tool=tool,
                trace_id=trace_id,
                args_keys=arg_keys,
                code=exc.code,
                error=str(exc),
            )
            return _failure_result(
                resolved_call_id,
                started,
                code=exc.code,
                message=str(exc),
                degraded=True,
            )
        except Exception as exc:
            logger.warning(
                "tool_failed",
                call_id=resolved_call_id,
                tool=tool,
                trace_id=trace_id,
                args_keys=arg_keys,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return _failure_result(
                resolved_call_id,
                started,
                code=DEFAULT_TOOL_ERROR_CODE,
                message=f"{type(exc).__name__}: {exc}",
                degraded=True,
            )

        latency_ms = _elapsed_ms(started)
        logger.info(
            "tool_call",
            call_id=resolved_call_id,
            tool=tool,
            trace_id=trace_id,
            args_keys=arg_keys,
            result_keys=sorted(payload.keys()),
            latency_ms=latency_ms,
        )
        return ToolResult(
            call_id=resolved_call_id,
            ok=True,
            result=payload,
            latency_ms=latency_ms,
            degraded=False,
            error=None,
        )


def _failure_result(
    call_id: str,
    started: float,
    *,
    code: str,
    message: str,
    degraded: bool,
) -> ToolResult:
    return ToolResult(
        call_id=call_id,
        ok=False,
        result={},
        latency_ms=_elapsed_ms(started),
        degraded=degraded,
        error=ToolError(code=code, message=message),
    )


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


__all__ = ["ToolHandler", "ToolRegistry"]
