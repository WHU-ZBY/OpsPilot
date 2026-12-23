"""Model gateway: tiered routing, structured output repair, retry/fallback, token accounting."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import litellm
import structlog
from litellm.exceptions import (
    LITELLM_EXCEPTION_TYPES,
    APIConnectionError,
    BadGatewayError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from pydantic import BaseModel

from opspilot.settings import Settings, get_settings

logger = structlog.get_logger(__name__)

Tier = Literal["triage", "logs", "diagnose", "plan"]

_TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    RateLimitError,
    Timeout,
    ServiceUnavailableError,
    APIConnectionError,
    InternalServerError,
    BadGatewayError,
)
_RETRYABLE_ERRORS: tuple[type[BaseException], ...] = (*_TRANSIENT_ERRORS, TimeoutError)
_GATEWAY_API_ERRORS: tuple[type[BaseException], ...] = tuple(
    dict.fromkeys(LITELLM_EXCEPTION_TYPES)
)


class GatewayError(Exception):
    """Base error for gateway failures (ERR_LLM / ERR_STRUCT taxonomy, design 07 §9)."""

    code: str = "ERR_LLM"

    def __init__(self, message: str, *, tokens: int = 0, attempts: int = 0) -> None:
        super().__init__(message)
        self.tokens = tokens
        self.attempts = attempts


class ModelCallError(GatewayError):
    """Model unreachable after retries/fallback (ERR_LLM)."""

    code = "ERR_LLM"

    def __init__(
        self,
        message: str,
        *,
        tier: Tier,
        model: str,
        tokens: int = 0,
        attempts: int = 0,
    ) -> None:
        super().__init__(message, tokens=tokens, attempts=attempts)
        self.tier = tier
        self.model = model


class StructuredOutputError(GatewayError):
    """Structured output still invalid after repair; caller degrades/escalates (ERR_STRUCT)."""

    code = "ERR_STRUCT"

    def __init__(
        self,
        message: str,
        *,
        tier: Tier,
        model: str,
        tokens: int,
        attempts: int,
        errors: list[str],
    ) -> None:
        super().__init__(message, tokens=tokens, attempts=attempts)
        self.tier = tier
        self.model = model
        self.errors = errors
        self.degraded = True


Strategy = Literal["json_schema", "json_object", "function", "repair"]


@dataclass(frozen=True)
class StructuredResult[T: BaseModel]:
    """Validated structured model output plus accounting metadata."""

    value: T
    model: str
    tokens: int
    tier: Tier
    strategy: Strategy
    attempts: int = 1
    repairs: int = 0
    fallback_used: bool = False


@dataclass(frozen=True)
class RawCompletion:
    """Provider-agnostic completion payload returned by the chat seam."""

    content: str | None
    tool_arguments: str | None
    model: str
    tokens: int


@dataclass(frozen=True)
class Span:
    """Trace span record (design 12 §6.2); T13 wires the hook to OTel/Langfuse."""

    trace_id: str
    span_id: str
    parent: str | None
    name: str
    kind: Literal["model"]
    attrs: Mapping[str, object]
    start: datetime
    end: datetime
    status: Literal["ok", "error"]
    error: str | None = None


SpanHook = Callable[[Span], None]


class ChatFn(Protocol):
    """Async completion seam; matches the subset of litellm.acompletion the gateway uses."""

    async def __call__(self, **kwargs: Any) -> RawCompletion: ...


@dataclass(frozen=True)
class ModelResult:
    """Result of a guarded model call with accounting metadata."""

    content: str
    model: str
    tokens: int
    tier: Tier
    attempts: int = 1
    fallback_used: bool = False
    tool_arguments: str | None = None


def _litellm_model_name(model: str) -> str:
    return model if "/" in model else f"openai/{model}"


def _to_raw_completion(response: Any) -> RawCompletion:
    choices = getattr(response, "choices", None) or []
    content: str | None = None
    tool_arguments: str | None = None
    if choices:
        message = choices[0].message
        raw_content = getattr(message, "content", None)
        if isinstance(raw_content, str):
            content = raw_content
        tool_calls = getattr(message, "tool_calls", None) or []
        if tool_calls:
            args = getattr(tool_calls[0].function, "arguments", None)
            if isinstance(args, str):
                tool_arguments = args
    raw_model = getattr(response, "model", None)
    usage = getattr(response, "usage", None)
    raw_tokens = getattr(usage, "total_tokens", 0) if usage is not None else 0
    tokens = int(raw_tokens) if isinstance(raw_tokens, (int, float)) else 0
    return RawCompletion(
        content=content,
        tool_arguments=tool_arguments,
        model=raw_model if isinstance(raw_model, str) else "",
        tokens=tokens,
    )


def _to_messages(
    prompt: str | Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    if isinstance(prompt, str):
        return [{"role": "user", "content": prompt}]
    return [dict(message) for message in prompt]


def _parse_structured[T: BaseModel](text: str | None, schema: type[T]) -> T:
    if text is None or not text.strip():
        raise ValueError("empty model output")
    return schema.model_validate_json(text)


class ModelGateway:
    """Single entry point for all model calls (design 07 §7.1; T02)."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        chat_fn: ChatFn | None = None,
        on_span: SpanHook | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        client: object | None = None,
        max_repairs: int = 2,
    ) -> None:
        self._settings = settings if settings is not None else get_settings()
        self._sleep = sleep if sleep is not None else _default_sleep
        self._on_span = on_span
        self._max_repairs = max_repairs
        self._chat_fn = chat_fn if chat_fn is not None else self._make_litellm_chat(client)

    def _make_litellm_chat(self, client: object | None) -> ChatFn:
        settings = self._settings

        async def chat(**kwargs: Any) -> RawCompletion:
            model = str(kwargs.pop("model"))
            extra: dict[str, Any] = {"client": client} if client is not None else {}
            response = await litellm.acompletion(
                **kwargs,
                model=_litellm_model_name(model),
                api_key=settings.opencode_api_key,
                api_base=settings.opencode_base_url,
                max_retries=0,
                **extra,
            )
            return _to_raw_completion(response)

        return chat

    def _model_for(self, tier: Tier) -> str:
        settings = self._settings
        models: dict[Tier, str] = {
            "triage": settings.model_triage,
            "logs": settings.model_logs,
            "diagnose": settings.model_diagnose,
            "plan": settings.model_plan,
        }
        return models[tier]

    async def guarded_call(
        self,
        prompt: str | Sequence[Mapping[str, object]],
        *,
        tier: Tier,
        trace_id: str | None = None,
        response_format: Mapping[str, object] | None = None,
        timeout_s: float | None = None,
        allow_fallback: bool = True,
    ) -> ModelResult:
        """Call a model with timeout, transient retry/backoff, and small-model fallback."""
        trace = trace_id if trace_id is not None else uuid.uuid4().hex
        return await self._guarded_call(
            _to_messages(prompt),
            tier=tier,
            trace_id=trace,
            response_format=response_format,
            timeout_s=timeout_s,
            allow_fallback=allow_fallback,
            strategy=None,
        )

    async def _guarded_call(
        self,
        messages: list[dict[str, object]],
        *,
        tier: Tier,
        trace_id: str,
        response_format: Mapping[str, object] | None = None,
        tools: Sequence[Mapping[str, object]] | None = None,
        tool_choice: object | None = None,
        timeout_s: float | None = None,
        allow_fallback: bool = True,
        strategy: Strategy | None = None,
    ) -> ModelResult:
        settings = self._settings
        primary = self._model_for(tier)
        candidates: list[tuple[str, bool]] = [(primary, False)]
        fallback = settings.model_fallback
        if allow_fallback and fallback and fallback != primary:
            candidates.append((fallback, True))
        timeout = timeout_s if timeout_s is not None else settings.model_timeout_s

        attempts = 0
        last_error: BaseException | None = None
        last_model = primary
        for model, fallback_used in candidates:
            last_model = model
            for retry in range(settings.model_max_retries + 1):
                attempts += 1
                try:
                    raw = await self._invoke(
                        model=model,
                        messages=messages,
                        tier=tier,
                        trace_id=trace_id,
                        timeout_s=timeout,
                        response_format=response_format,
                        tools=tools,
                        tool_choice=tool_choice,
                        attempt=attempts,
                        fallback_used=fallback_used,
                        strategy=strategy,
                    )
                except _RETRYABLE_ERRORS as exc:
                    last_error = exc
                    if retry < settings.model_max_retries:
                        delay = settings.model_retry_base_delay_s * (2**retry)
                        await self._sleep(delay)
                    continue
                except _GATEWAY_API_ERRORS as exc:
                    raise ModelCallError(
                        f"model call failed for tier={tier} model={model}: {exc}",
                        tier=tier,
                        model=model,
                        tokens=0,
                        attempts=attempts,
                    ) from exc
                return ModelResult(
                    content=raw.content or "",
                    model=model,
                    tokens=raw.tokens,
                    tier=tier,
                    attempts=attempts,
                    fallback_used=fallback_used,
                    tool_arguments=raw.tool_arguments,
                )
        raise ModelCallError(
            f"model call failed for tier={tier} after {attempts} attempts: {last_error}",
            tier=tier,
            model=last_model,
            tokens=0,
            attempts=attempts,
        ) from last_error

    async def structured_call[T: BaseModel](
        self,
        prompt: str,
        schema: type[T],
        *,
        tier: Tier,
        trace_id: str | None = None,
        allow_fallback: bool = True,
    ) -> StructuredResult[T]:
        trace = trace_id if trace_id is not None else uuid.uuid4().hex
        schema_def = schema.model_json_schema()
        schema_text = json.dumps(schema_def, ensure_ascii=False)
        json_schema_format: dict[str, object] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema.__name__,
                "schema": schema_def,
                "strict": True,
            },
        }
        base_messages: list[dict[str, object]] = [{"role": "user", "content": prompt}]

        errors: list[str] = []
        total_tokens = 0
        attempts = 0
        any_fallback = False
        last_output: str | None = None
        last_error = ""
        last_model = self._model_for(tier)

        def success(value: T, strategy: Strategy, repairs: int) -> StructuredResult[T]:
            return StructuredResult(
                value=value,
                model=last_model,
                tokens=total_tokens,
                tier=tier,
                strategy=strategy,
                attempts=attempts,
                repairs=repairs,
                fallback_used=any_fallback,
            )

        async def attempt(
            strategy: Strategy,
            messages: list[dict[str, object]],
            *,
            response_format: Mapping[str, object] | None = None,
            tools: Sequence[Mapping[str, object]] | None = None,
            tool_choice: object | None = None,
        ) -> T | None:
            nonlocal total_tokens, attempts, any_fallback, last_output, last_error, last_model
            try:
                result = await self._guarded_call(
                    messages,
                    tier=tier,
                    trace_id=trace,
                    response_format=response_format,
                    tools=tools,
                    tool_choice=tool_choice,
                    allow_fallback=allow_fallback,
                    strategy=strategy,
                )
            except ModelCallError as exc:
                raise ModelCallError(
                    str(exc),
                    tier=exc.tier,
                    model=exc.model,
                    tokens=total_tokens + exc.tokens,
                    attempts=attempts + exc.attempts,
                ) from exc
            attempts += result.attempts
            total_tokens += result.tokens
            any_fallback = any_fallback or result.fallback_used
            last_model = result.model
            last_output = result.tool_arguments if strategy == "function" else result.content
            try:
                value = _parse_structured(last_output, schema)
            except ValueError as exc:
                last_error = str(exc)
                errors.append(f"{strategy}: {last_error}")
                return None
            return value

        value = await attempt(
            "json_schema", base_messages, response_format=json_schema_format
        )
        if value is not None:
            return success(value, "json_schema", 0)

        json_object_messages: list[dict[str, object]] = [
            {
                "role": "user",
                "content": f"{prompt}\n\n只返回符合以下 JSON Schema 的 JSON 对象:\n{schema_text}",
            }
        ]
        value = await attempt(
            "json_object",
            json_object_messages,
            response_format={"type": "json_object"},
        )
        if value is not None:
            return success(value, "json_object", 0)

        tool_def: dict[str, object] = {
            "type": "function",
            "function": {
                "name": schema.__name__,
                "description": f"Return a {schema.__name__} object",
                "parameters": schema_def,
            },
        }
        value = await attempt(
            "function",
            base_messages,
            tools=[tool_def],
            tool_choice={"type": "function", "function": {"name": schema.__name__}},
        )
        if value is not None:
            return success(value, "function", 0)

        for repair in range(1, self._max_repairs + 1):
            repair_messages: list[dict[str, object]] = [
                *base_messages,
                {"role": "assistant", "content": last_output or ""},
                {
                    "role": "user",
                    "content": (
                        f"上一次输出未通过校验: {last_error}\n"
                        f"请修正并只返回符合以下 JSON Schema 的 JSON:\n{schema_text}"
                    ),
                },
            ]
            value = await attempt(
                "repair",
                repair_messages,
                response_format=json_schema_format,
            )
            if value is not None:
                return success(value, "repair", repair)

        raise StructuredOutputError(
            f"structured output failed for {schema.__name__} "
            f"after {attempts} attempts: {last_error}",
            tier=tier,
            model=last_model,
            tokens=total_tokens,
            attempts=attempts,
            errors=errors,
        )

    async def _invoke(
        self,
        *,
        model: str,
        messages: list[dict[str, object]],
        tier: Tier,
        trace_id: str,
        timeout_s: float,
        response_format: Mapping[str, object] | None,
        tools: Sequence[Mapping[str, object]] | None,
        tool_choice: object | None,
        attempt: int,
        fallback_used: bool,
        strategy: Strategy | None,
    ) -> RawCompletion:
        start = datetime.now(UTC)
        attrs: dict[str, object] = {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "opencode",
            "gen_ai.request.model": model,
            "ops.tier": tier,
            "ops.attempt": attempt,
            "ops.fallback": fallback_used,
        }
        if strategy is not None:
            attrs["ops.strategy"] = strategy
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "timeout": timeout_s,
        }
        if response_format is not None:
            kwargs["response_format"] = dict(response_format)
        if tools is not None:
            kwargs["tools"] = [dict(tool) for tool in tools]
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        try:
            raw = await asyncio.wait_for(self._chat_fn(**kwargs), timeout=timeout_s)
        except Exception as exc:
            end = datetime.now(UTC)
            attrs["error.type"] = type(exc).__name__
            attrs["ops.duration_ms"] = round((end - start).total_seconds() * 1000, 3)
            logger.warning(
                "model_call",
                trace_id=trace_id,
                tier=tier,
                model=model,
                attempt=attempt,
                strategy=strategy,
                fallback_used=fallback_used,
                status="error",
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=attrs["ops.duration_ms"],
            )
            self._emit(
                Span(
                    trace_id=trace_id,
                    span_id=uuid.uuid4().hex,
                    parent=None,
                    name="model.chat",
                    kind="model",
                    attrs=attrs,
                    start=start,
                    end=end,
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            raise
        end = datetime.now(UTC)
        attrs["gen_ai.response.model"] = raw.model
        attrs["gen_ai.usage.total_tokens"] = raw.tokens
        attrs["ops.duration_ms"] = round((end - start).total_seconds() * 1000, 3)
        logger.info(
            "model_call",
            trace_id=trace_id,
            tier=tier,
            model=model,
            response_model=raw.model,
            attempt=attempt,
            strategy=strategy,
            fallback_used=fallback_used,
            status="ok",
            tokens=raw.tokens,
            duration_ms=attrs["ops.duration_ms"],
        )
        self._emit(
            Span(
                trace_id=trace_id,
                span_id=uuid.uuid4().hex,
                parent=None,
                name="model.chat",
                kind="model",
                attrs=attrs,
                start=start,
                end=end,
                status="ok",
            )
        )
        return raw

    def _emit(self, span: Span) -> None:
        if self._on_span is not None:
            try:
                self._on_span(span)
            except Exception as exc:
                logger.warning("span_hook_failed", error=str(exc))
        from opspilot.observability.tracing import publish_gateway_span

        publish_gateway_span(span)


async def _default_sleep(delay: float) -> None:
    await asyncio.sleep(delay)


__all__ = [
    "ChatFn",
    "GatewayError",
    "ModelCallError",
    "ModelGateway",
    "ModelResult",
    "RawCompletion",
    "Span",
    "SpanHook",
    "Strategy",
    "StructuredOutputError",
    "StructuredResult",
    "Tier",
]
