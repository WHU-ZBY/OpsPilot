"""Deterministic mocks for model/tool calls (scaffold)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeStructuredModel:
    """Returns a canned dict regardless of prompt, recording prompts for assertions."""

    def __init__(self, response: Mapping[str, Any]) -> None:
        self._response = dict(response)
        self.calls: list[str] = []

    def structured_call(self, prompt: str, schema: object | None = None) -> dict[str, Any]:
        self.calls.append(prompt)
        return dict(self._response)
