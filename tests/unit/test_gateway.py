"""Unit tests for the model gateway (T02): routing, retries, structured output, tokens."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langgraph.graph import END, START, StateGraph
from litellm.exceptions import AuthenticationError, RateLimitError, Timeout
from pydantic import BaseModel

from opspilot.models.gateway import (
    ModelCallError,
    ModelGateway,
    RawCompletion,
    Span,
    StructuredOutputError,
)
from opspilot.state import IncidentState
from tests.mocks import ReplayChat, SleepRecorder, completion, gateway_settings


class DiagnoseOut(BaseModel):
    root_cause: str
    confidence: float


async def test_guarded_call_routes_tier_model_and_emits_span() -> None:
    chat = ReplayChat([completion(content="pong", model="m-diagnose", tokens=7)])
    spans: list[Span] = []
    gateway = ModelGateway(gateway_settings(), chat_fn=chat, on_span=spans.append)

    result = await gateway.guarded_call("ping", tier="diagnose", trace_id="trace-1")

    assert result.content == "pong"
    assert result.model == "m-diagnose"
    assert result.tokens == 7
    assert result.fallback_used is False
    assert chat.calls[0]["model"] == "m-diagnose"
    assert chat.calls[0]["messages"] == [{"role": "user", "content": "ping"}]

    assert len(spans) == 1
    span = spans[0]
    assert span.trace_id == "trace-1"
    assert span.kind == "model"
    assert span.status == "ok"
    assert span.attrs["gen_ai.request.model"] == "m-diagnose"
    assert span.attrs["ops.tier"] == "diagnose"
    assert span.attrs["gen_ai.usage.total_tokens"] == 7
    assert isinstance(span.attrs["ops.duration_ms"], float)


def _rate_limit_error() -> BaseException:
    exc: BaseException = RateLimitError("429", llm_provider="openai", model="m")
    return exc


def _timeout_error() -> BaseException:
    exc: BaseException = Timeout("timeout", model="m", llm_provider="openai")
    return exc


def _auth_error() -> BaseException:
    exc: BaseException = AuthenticationError("bad key", llm_provider="openai", model="m")
    return exc


async def test_guarded_call_retries_rate_limit_with_exponential_backoff() -> None:
    chat = ReplayChat(
        [
            _rate_limit_error(),
            _rate_limit_error(),
            completion(content="ok", model="m-triage", tokens=5),
        ]
    )
    sleep = SleepRecorder()
    spans: list[Span] = []
    gateway = ModelGateway(gateway_settings(), chat_fn=chat, on_span=spans.append, sleep=sleep)

    result = await gateway.guarded_call("ping", tier="triage", trace_id="t-retry")

    assert result.content == "ok"
    assert result.attempts == 3
    assert result.fallback_used is False
    assert sleep.delays == [0.5, 1.0]
    assert [call["model"] for call in chat.calls] == ["m-triage"] * 3
    assert [span.status for span in spans] == ["error", "error", "ok"]
    assert all(span.trace_id == "t-retry" for span in spans)
    assert "error.type" in spans[0].attrs
    assert "error.type" in spans[1].attrs


async def test_guarded_call_falls_back_to_small_model_after_timeouts() -> None:
    chat = ReplayChat(
        [
            _timeout_error(),
            _timeout_error(),
            completion(content="fallback ok", model="m-fallback", tokens=4),
        ]
    )
    sleep = SleepRecorder()
    spans: list[Span] = []
    gateway = ModelGateway(
        gateway_settings(model_max_retries=1, model_retry_base_delay_s=0.25),
        chat_fn=chat,
        on_span=spans.append,
        sleep=sleep,
    )

    result = await gateway.guarded_call("ping", tier="diagnose", trace_id="t-fallback")

    assert result.content == "fallback ok"
    assert result.model == "m-fallback"
    assert result.fallback_used is True
    assert result.attempts == 3
    assert sleep.delays == [0.25]
    assert [call["model"] for call in chat.calls] == [
        "m-diagnose",
        "m-diagnose",
        "m-fallback",
    ]
    assert [span.status for span in spans] == ["error", "error", "ok"]
    assert spans[-1].attrs["ops.fallback"] is True


async def test_guarded_call_enforces_timeout_and_retries() -> None:
    calls: list[str] = []

    async def chat(**kwargs: Any) -> RawCompletion:
        calls.append(str(kwargs["model"]))
        if len(calls) == 1:
            await asyncio.sleep(5)
        return completion(content="recovered", model="m-triage", tokens=3)

    spans: list[Span] = []
    gateway = ModelGateway(
        gateway_settings(
            model_timeout_s=0.01,
            model_max_retries=1,
            model_retry_base_delay_s=0.0,
        ),
        chat_fn=chat,
        on_span=spans.append,
        sleep=SleepRecorder(),
    )

    result = await gateway.guarded_call("slow", tier="triage", trace_id="t-timeout")

    assert result.content == "recovered"
    assert result.attempts == 2
    assert calls == ["m-triage", "m-triage"]
    assert [span.status for span in spans] == ["error", "ok"]
    assert spans[0].attrs["error.type"] == "TimeoutError"


async def test_guarded_call_raises_model_call_error_when_all_attempts_fail() -> None:
    chat = ReplayChat([_timeout_error() for _ in range(4)])
    gateway = ModelGateway(
        gateway_settings(model_max_retries=1, model_retry_base_delay_s=0.1),
        chat_fn=chat,
        sleep=SleepRecorder(),
    )

    with pytest.raises(ModelCallError) as excinfo:
        await gateway.guarded_call("ping", tier="diagnose", trace_id="t-fail")

    error = excinfo.value
    assert error.code == "ERR_LLM"
    assert error.attempts == 4
    assert error.tokens == 0
    assert len(chat.calls) == 4


async def test_guarded_call_does_not_retry_non_transient_errors() -> None:
    chat = ReplayChat([_auth_error()])
    gateway = ModelGateway(
        gateway_settings(),
        chat_fn=chat,
        sleep=SleepRecorder(),
    )

    with pytest.raises(ModelCallError) as excinfo:
        await gateway.guarded_call("ping", tier="plan", trace_id="t-auth")

    assert excinfo.value.attempts == 1
    assert len(chat.calls) == 1


async def test_structured_call_validates_against_schema() -> None:
    chat = ReplayChat(
        [completion(content='{"root_cause":"oom","confidence":0.9}', model="m-diagnose", tokens=12)]
    )
    gateway = ModelGateway(gateway_settings(), chat_fn=chat, sleep=SleepRecorder())

    result = await gateway.structured_call(
        "diagnose incident", DiagnoseOut, tier="diagnose", trace_id="t-structured"
    )

    assert result.value == DiagnoseOut(root_cause="oom", confidence=0.9)
    assert result.strategy == "json_schema"
    assert result.model == "m-diagnose"
    assert result.tokens == 12
    assert result.attempts == 1
    assert result.repairs == 0
    call = chat.calls[0]
    assert call["messages"] == [{"role": "user", "content": "diagnose incident"}]
    schema_format = call["response_format"]
    assert schema_format["type"] == "json_schema"
    assert schema_format["json_schema"]["name"] == "DiagnoseOut"
    assert schema_format["json_schema"]["strict"] is True


async def test_structured_call_falls_back_to_json_object_mode() -> None:
    chat = ReplayChat(
        [
            completion(content="not json", model="m-triage", tokens=4),
            completion(content='{"root_cause":"oom","confidence":0.5}', model="m-triage", tokens=6),
        ]
    )
    gateway = ModelGateway(gateway_settings(), chat_fn=chat, sleep=SleepRecorder())

    result = await gateway.structured_call(
        "diagnose incident", DiagnoseOut, tier="triage", trace_id="t-jsonobj"
    )

    assert result.value == DiagnoseOut(root_cause="oom", confidence=0.5)
    assert result.strategy == "json_object"
    assert result.attempts == 2
    assert result.repairs == 0
    assert result.tokens == 10
    assert chat.calls[1]["response_format"] == {"type": "json_object"}
    assert "root_cause" in chat.calls[1]["messages"][0]["content"]


async def test_structured_call_repairs_invalid_output_then_succeeds() -> None:
    chat = ReplayChat(
        [
            completion(content="not json", model="m-diagnose", tokens=10),
            completion(content='{"root_cause":"oom"}', model="m-diagnose", tokens=11),
            completion(tool_arguments='{"confidence":0.9}', model="m-diagnose", tokens=12),
            completion(
                content='{"root_cause":"oom","confidence":0.9}',
                model="m-diagnose",
                tokens=13,
            ),
        ]
    )
    gateway = ModelGateway(gateway_settings(), chat_fn=chat, sleep=SleepRecorder())

    result = await gateway.structured_call(
        "diagnose incident", DiagnoseOut, tier="diagnose", trace_id="t-repair"
    )

    assert result.value == DiagnoseOut(root_cause="oom", confidence=0.9)
    assert result.strategy == "repair"
    assert result.repairs == 1
    assert result.attempts == 4
    assert result.tokens == 46
    assert chat.calls[2]["tools"][0]["function"]["name"] == "DiagnoseOut"
    assert chat.calls[2]["tool_choice"] == {
        "type": "function",
        "function": {"name": "DiagnoseOut"},
    }
    repair_call = chat.calls[3]
    assert repair_call["response_format"]["type"] == "json_schema"
    repair_messages = repair_call["messages"]
    assert repair_messages[0] == {"role": "user", "content": "diagnose incident"}
    assert repair_messages[1] == {"role": "assistant", "content": '{"confidence":0.9}'}
    assert repair_messages[2]["role"] == "user"
    assert "root_cause" in repair_messages[2]["content"]


async def test_structured_call_exhausted_repair_degrades_to_human() -> None:
    invalid = completion(content='{"root_cause":"oom"}', model="m-diagnose", tokens=10)
    chat = ReplayChat([invalid for _ in range(5)])
    gateway = ModelGateway(gateway_settings(), chat_fn=chat, sleep=SleepRecorder())

    with pytest.raises(StructuredOutputError) as excinfo:
        await gateway.structured_call(
            "diagnose incident", DiagnoseOut, tier="diagnose", trace_id="t-degrade"
        )

    error = excinfo.value
    assert error.code == "ERR_STRUCT"
    assert error.degraded is True
    assert error.tokens == 50
    assert error.attempts == 5
    assert len(error.errors) == 5
    assert len(chat.calls) == 5


async def test_gateway_tokens_accumulate_into_state_token_spent() -> None:
    async def chat(**kwargs: Any) -> RawCompletion:
        model = str(kwargs["model"])
        tokens = 11 if model == "m-logs" else 22
        return completion(content="ok", model=model, tokens=tokens)

    gateway = ModelGateway(gateway_settings(), chat_fn=chat, sleep=SleepRecorder())
    graph: StateGraph[IncidentState, None, IncidentState, IncidentState] = StateGraph(
        IncidentState
    )

    async def logs_node(state: IncidentState) -> dict[str, object]:
        result = await gateway.guarded_call("logs", tier="logs", trace_id="t-token")
        return {"token_spent": result.tokens}

    async def metrics_node(state: IncidentState) -> dict[str, object]:
        result = await gateway.guarded_call("metrics", tier="triage", trace_id="t-token")
        return {"token_spent": result.tokens}

    graph.add_node("logs", logs_node)
    graph.add_node("metrics", metrics_node)
    graph.add_edge(START, "logs")
    graph.add_edge(START, "metrics")
    graph.add_edge("logs", END)
    graph.add_edge("metrics", END)

    out = await graph.compile().ainvoke({"incident_id": "inc-1"})

    assert out["token_spent"] == 33
