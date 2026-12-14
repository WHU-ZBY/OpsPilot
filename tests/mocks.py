"""Deterministic mocks for model/tool calls (scaffold)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from opspilot.state import IncidentState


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
