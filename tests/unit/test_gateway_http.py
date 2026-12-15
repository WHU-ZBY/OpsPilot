"""Wire-level replay tests for the litellm adapter using respx (T02)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
import respx
from openai import AsyncOpenAI
from pydantic import BaseModel

from opspilot.models.gateway import ModelGateway, Span
from opspilot.settings import Settings
from tests.mocks import SleepRecorder, gateway_settings


class TriageOut(BaseModel):
    is_noise: bool
    severity: str


def _http_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "model_triage": "deepseek-v4.1-flash",
        "model_fallback": "deepseek-v4.1-flash-fallback",
        "model_max_retries": 1,
        "model_retry_base_delay_s": 0.25,
    }
    defaults.update(overrides)
    return gateway_settings(**defaults)


def _completion_body(
    content: str,
    *,
    model: str = "deepseek-v4.1-flash",
    total_tokens: int = 15,
) -> dict[str, object]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 9,
            "completion_tokens": total_tokens - 9,
            "total_tokens": total_tokens,
        },
    }


@pytest.fixture
async def legacy_client() -> AsyncIterator[AsyncOpenAI]:
    # openai 3.x accepts a legacy httpx client at runtime; respx only intercepts httpx.
    http_client = cast(Any, httpx.AsyncClient())
    client = AsyncOpenAI(
        api_key="test-key",
        base_url="https://gw.test/v1",
        http_client=http_client,
        max_retries=0,
    )
    try:
        yield client
    finally:
        await client.close()


@respx.mock
async def test_respx_replays_structured_call_wire_contract(
    legacy_client: AsyncOpenAI,
) -> None:
    route = respx.post("https://gw.test/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json=_completion_body('{"is_noise":false,"severity":"critical"}'),
        )
    )
    spans: list[Span] = []
    gateway = ModelGateway(_http_settings(), on_span=spans.append, client=legacy_client)

    result = await gateway.structured_call(
        "classify alert", TriageOut, tier="triage", trace_id="trace-http"
    )

    assert result.value == TriageOut(is_noise=False, severity="critical")
    assert result.model == "deepseek-v4.1-flash"
    assert result.tokens == 15
    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer test-key"
    payload = json.loads(request.content)
    assert payload["model"] == "deepseek-v4.1-flash"
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["name"] == "TriageOut"
    assert payload["messages"] == [{"role": "user", "content": "classify alert"}]
    assert spans[0].trace_id == "trace-http"
    assert spans[0].attrs["gen_ai.response.model"] == "deepseek-v4.1-flash"
    assert spans[0].attrs["gen_ai.usage.total_tokens"] == 15


@respx.mock
async def test_respx_replays_rate_limit_then_success(legacy_client: AsyncOpenAI) -> None:
    route = respx.post("https://gw.test/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(
                429,
                json={"error": {"message": "rate limited", "type": "rate_limit_error"}},
            ),
            httpx.Response(200, json=_completion_body("pong", total_tokens=4)),
        ]
    )
    sleeps = SleepRecorder()
    gateway = ModelGateway(_http_settings(), client=legacy_client, sleep=sleeps)

    result = await gateway.guarded_call("ping", tier="triage", trace_id="trace-retry")

    assert result.content == "pong"
    assert result.attempts == 2
    assert route.call_count == 2
    assert sleeps.delays == [0.25]
