"""Deterministic mocks for model/tool calls (scaffold + gateway replay)."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from opspilot.models.gateway import RawCompletion
from opspilot.settings import Settings
from opspilot.state import IncidentState
from opspilot.tools.spec import ToolSpec


def query_tool_spec(**overrides: Any) -> ToolSpec:
    """Deterministic read-only ToolSpec for tool-layer tests."""
    defaults: dict[str, Any] = {
        "name": "prom_query_range",
        "description": "查询 Prometheus 指标时间序列",
        "args_schema": {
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
        "timeout_ms": 100,
    }
    defaults.update(overrides)
    return ToolSpec(**defaults)


def gateway_settings(**overrides: Any) -> Settings:
    """Build deterministic gateway settings for tests."""
    defaults: dict[str, Any] = {
        "opencode_api_key": "test-key",
        "opencode_base_url": "https://gw.test/v1",
        "model_triage": "m-triage",
        "model_logs": "m-logs",
        "model_diagnose": "m-diagnose",
        "model_plan": "m-plan",
        "model_fallback": "m-fallback",
        "model_timeout_s": 5.0,
        "model_max_retries": 2,
        "model_retry_base_delay_s": 0.5,
    }
    defaults.update(overrides)
    return Settings(**defaults)


class SleepRecorder:
    """Async sleep seam that records requested backoff delays instead of sleeping."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def completion(
    *,
    content: str | None = None,
    tool_arguments: str | None = None,
    model: str = "m",
    tokens: int = 0,
) -> RawCompletion:
    """Build a canned RawCompletion for gateway tests."""
    return RawCompletion(
        content=content,
        tool_arguments=tool_arguments,
        model=model,
        tokens=tokens,
    )


class ReplayChat:
    """Deterministic async ChatFn: replays scripted completions or exceptions in order."""

    def __init__(self, script: Sequence[RawCompletion | BaseException]) -> None:
        self._script = deque(script)
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> RawCompletion:
        self.calls.append(kwargs)
        if not self._script:
            raise AssertionError("ReplayChat script exhausted")
        item = self._script.popleft()
        if isinstance(item, BaseException):
            raise item
        return item


class FakeStructuredModel:
    """Returns a canned dict regardless of prompt, recording prompts for assertions."""

    def __init__(self, response: Mapping[str, Any]) -> None:
        self._response = dict(response)
        self.calls: list[str] = []

    def structured_call(self, prompt: str, schema: object | None = None) -> dict[str, Any]:
        self.calls.append(prompt)
        return dict(self._response)


def logs_update(state: IncidentState) -> IncidentState:
    return {"investigation_rounds": 1, "token_spent": 100}


def metrics_update(state: IncidentState) -> IncidentState:
    return {"investigation_rounds": 1, "token_spent": 50}
