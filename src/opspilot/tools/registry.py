"""Tool registry: guarded invocation with timeout and failure isolation."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog

from opspilot.auditor import AuditLogger, AuditWriteError
from opspilot.models import SourceType
from opspilot.observability.tracing import record_span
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

    def __init__(self, *, audit: AuditLogger | None = None) -> None:
        self._entries: dict[str, _Entry] = {}
        self._guard = ToolGuard()
        self._audit = audit
        self._pending_audits: list[tuple[str, dict[str, object]]] = []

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
        started_at = datetime.now(UTC)
        result = await self._invoke_guarded(
            tool, args, call_id=call_id, trace_id=trace_id
        )
        await self._audit_call(result, tool, trace_id)
        attrs: dict[str, object] = {
            "gen_ai.operation.name": "execute_tool",
            "ops.tool": tool,
            "ops.tool.ok": result.ok,
            "ops.tool.degraded": result.degraded,
        }
        error: str | None = None
        if result.error is not None:
            attrs["error.type"] = result.error.code
            error = result.error.message
        record_span(
            f"tool.{tool}",
            "tool",
            attrs=attrs,
            start=started_at,
            end=datetime.now(UTC),
            status="error" if not result.ok else "ok",
            error=error,
            trace_id=trace_id,
        )
        return result

    async def _invoke_guarded(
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


    async def _audit_call(
        self, result: ToolResult, tool: str, trace_id: str | None
    ) -> None:
        if self._audit is None:
            return
        await self._flush_audit_buffer()
        payload: dict[str, object] = {
            "tool": tool,
            "call_id": result.call_id,
            "ok": result.ok,
            "degraded": result.degraded,
            "error_code": result.error.code if result.error is not None else None,
            "trace_id": trace_id,
        }
        try:
            await self._audit.log(action="tool.call", actor="system", payload=payload)
        except AuditWriteError as exc:
            if len(self._pending_audits) >= 100:
                self._pending_audits.pop(0)
            self._pending_audits.append(("tool.call", payload))
            logger.warning(
                "tool_audit_buffered",
                tool=tool,
                call_id=result.call_id,
                buffered=len(self._pending_audits),
                error=str(exc),
            )

    async def _flush_audit_buffer(self) -> None:
        if self._audit is None:
            return
        while self._pending_audits:
            action, payload = self._pending_audits[0]
            try:
                await self._audit.log(action=action, actor="system", payload=payload)
            except AuditWriteError:
                return
            self._pending_audits.pop(0)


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
