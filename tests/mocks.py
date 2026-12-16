"""Deterministic mocks for model/tool calls (scaffold + gateway replay)."""

from __future__ import annotations

import asyncio
import json
import re
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from opspilot.agents.diagnose import DiagnoseConfig, Diagnoser
from opspilot.models.gateway import ChatFn, ModelGateway, RawCompletion, Span
from opspilot.settings import Settings
from opspilot.state import IncidentState
from opspilot.tools.readonly import (
    InMemoryTopology,
    ReadonlySources,
    StaticGitHistory,
    build_readonly_registry,
)
from opspilot.tools.readonly.protocols import LogsSource, MetricsSource
from opspilot.tools.registry import ToolRegistry
from opspilot.tools.spec import ToolExecutionError, ToolSpec

LOKI_QUERY_ARGS: dict[str, object] = {
    "query": '{app="svc-a"} |= "OOM"',
    "start": "2026-12-13T07:55:00Z",
    "end": "2026-12-13T08:05:00Z",
}
PROM_QUERY_ARGS: dict[str, object] = {
    "query": "container_memory_usage_bytes",
    "start": "2026-12-13T07:55:00Z",
    "end": "2026-12-13T08:05:00Z",
}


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


ScriptItem = RawCompletion | BaseException | Callable[[dict[str, Any]], RawCompletion]


class ModelScript:
    """Parallel-safe ChatFn replaying per-model response queues or callables."""

    def __init__(self, scripts: Mapping[str, Sequence[ScriptItem]]) -> None:
        self._queues = {model: deque(items) for model, items in scripts.items()}
        self._lock = asyncio.Lock()
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> RawCompletion:
        model = str(kwargs["model"])
        async with self._lock:
            self.calls.append(kwargs)
            queue = self._queues.get(model)
            if not queue:
                raise AssertionError(f"ModelScript has no responses for {model}")
            item = queue.popleft()
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, RawCompletion):
            return item
        return item(kwargs)

    def pending(self, model: str) -> int:
        return len(self._queues.get(model, ()))


def decision_completion(
    action: str = "finish",
    *,
    tool: str | None = None,
    args: Mapping[str, object] | None = None,
    sufficient: bool = False,
    thought: str = "",
    model: str = "m",
    tokens: int = 10,
) -> RawCompletion:
    """Build a ReActDecision JSON completion for the model script."""
    payload: dict[str, object] = {
        "thought": thought,
        "action": action,
        "tool": tool,
        "args": dict(args or {}),
        "sufficient": sufficient,
    }
    return completion(content=json.dumps(payload), model=model, tokens=tokens)


def diagnose_completion(
    hypotheses: Sequence[Mapping[str, object]],
    *,
    root_cause_index: int = 0,
    need_more: bool = False,
    model: str = "m-diagnose",
    tokens: int = 10,
) -> RawCompletion:
    """Build a DiagnoseDecision JSON completion for the model script."""
    payload: dict[str, object] = {
        "hypotheses": [dict(hypothesis) for hypothesis in hypotheses],
        "root_cause_index": root_cause_index,
        "need_more": need_more,
    }
    return completion(content=json.dumps(payload), model=model, tokens=tokens)


def make_gateway(chat_fn: ChatFn, *, spans: list[Span] | None = None) -> ModelGateway:
    """Deterministic gateway settings + injected chat seam for graph tests."""
    return ModelGateway(
        gateway_settings(model_max_retries=0, model_retry_base_delay_s=0.0),
        chat_fn=chat_fn,
        sleep=SleepRecorder(),
        on_span=spans.append if spans is not None else None,
    )


def make_diagnoser(
    script: ModelScript,
    *,
    config: DiagnoseConfig | None = None,
) -> Diagnoser:
    return Diagnoser(
        make_gateway(script),
        config if config is not None else DiagnoseConfig(),
    )


def prompt_evidence_ids(kwargs: dict[str, Any]) -> list[str]:
    prompt = str(kwargs.get("messages", [{}])[0].get("content", ""))
    matches = re.findall(r'"evidence_id":\s*"([^"]+)"', prompt)
    return list(dict.fromkeys(matches))


def diagnosis_from_prompt(
    *,
    confidence: float = 0.9,
    need_more: bool = False,
    statement: str = "memory leak in svc-a",
    tokens: int = 10,
) -> Callable[[dict[str, Any]], RawCompletion]:
    """Build a diagnose response callable citing evidence ids found in the prompt."""

    def respond(kwargs: dict[str, Any]) -> RawCompletion:
        evidence_ids = prompt_evidence_ids(kwargs)
        return diagnose_completion(
            [
                {
                    "statement": statement,
                    "confidence": confidence,
                    "evidence_ids": evidence_ids,
                }
            ],
            need_more=need_more,
            model="m-diagnose",
            tokens=tokens,
        )

    return respond


class FakeLogsSource:
    def __init__(
        self,
        *,
        fail: bool = False,
        payload: Mapping[str, object] | None = None,
    ) -> None:
        self.fail = fail
        self.payload = (
            dict(payload)
            if payload is not None
            else {
                "streams": [
                    {
                        "stream": {"app": "svc-a"},
                        "values": [["2026-12-13T08:00:00Z", "OutOfMemoryError"]],
                    }
                ]
            }
        )
        self.calls: list[dict[str, object]] = []

    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        limit: int = 100,
    ) -> dict[str, object]:
        self.calls.append({"query": query, "start": start, "end": end, "limit": limit})
        if self.fail:
            raise ToolExecutionError("loki unavailable")
        return dict(self.payload)


class FakeMetricsSource:
    def __init__(
        self,
        *,
        fail: bool = False,
        payload: Mapping[str, object] | None = None,
    ) -> None:
        self.fail = fail
        self.payload = (
            dict(payload)
            if payload is not None
            else {
                "series": [
                    {
                        "metric": {
                            "__name__": "container_memory_usage_bytes",
                            "service": "svc-a",
                        },
                        "values": [[1734076800, "734003200"]],
                    }
                ]
            }
        )
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def _respond(self, method: str, args: dict[str, object]) -> dict[str, object]:
        self.calls.append((method, args))
        if self.fail:
            raise ToolExecutionError("prometheus unavailable")
        return dict(self.payload)

    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        step: str = "60s",
    ) -> dict[str, object]:
        return await self._respond(
            "query_range",
            {"query": query, "start": start, "end": end, "step": step},
        )

    async def query(self, query: str) -> dict[str, object]:
        return await self._respond("query", {"query": query})

    async def labels(self) -> dict[str, object]:
        return await self._respond("labels", {})

    async def series(self, match: str) -> dict[str, object]:
        return await self._respond("series", {"match": match})


def readonly_registry(
    *,
    metrics: MetricsSource | None = None,
    logs: LogsSource | None = None,
) -> ToolRegistry:
    return build_readonly_registry(
        ReadonlySources(
            metrics=metrics if metrics is not None else FakeMetricsSource(),
            logs=logs if logs is not None else FakeLogsSource(),
            topology=InMemoryTopology({"svc-a": ["db"]}),
            git=StaticGitHistory(),
        )
    )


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
