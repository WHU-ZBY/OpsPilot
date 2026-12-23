"""Chat fixture record/replay for deterministic, layer-replacable trace replay (TM-OBS-03)."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict, deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from opspilot.models.gateway import ChatFn, RawCompletion


def _make_key(model: str, messages: object) -> str:
    canonical = json.dumps(messages, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha1(f"{model}|{canonical}".encode()).hexdigest()[:12]
    return f"{model}:{digest}"


def _completion_payload(completion: RawCompletion) -> dict[str, object]:
    return {
        "content": completion.content,
        "tool_arguments": completion.tool_arguments,
        "model": completion.model,
        "tokens": completion.tokens,
    }


def _completion_from_payload(payload: Mapping[str, object]) -> RawCompletion:
    content = payload.get("content")
    tool_arguments = payload.get("tool_arguments")
    raw_tokens = payload.get("tokens", 0)
    tokens = int(raw_tokens) if isinstance(raw_tokens, int | float) else 0
    return RawCompletion(
        content=content if isinstance(content, str) else None,
        tool_arguments=tool_arguments if isinstance(tool_arguments, str) else None,
        model=str(payload.get("model", "")),
        tokens=tokens,
    )


class RecordingChat:
    """Wraps a ChatFn and records every request/response pair into a JSON fixture."""

    def __init__(self, inner: ChatFn) -> None:
        self._inner = inner
        self.entries: list[dict[str, object]] = []

    async def __call__(self, **kwargs: Any) -> RawCompletion:
        model = str(kwargs.get("model", ""))
        messages = kwargs.get("messages")
        key = _make_key(model, messages)
        result = await self._inner(**kwargs)
        self.entries.append(
            {
                "key": key,
                "model": model,
                "messages": messages,
                "response": _completion_payload(result),
            }
        )
        return result

    def save(self, path: Path) -> None:
        path.write_text(
            json.dumps({"entries": self.entries}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


class ReplayChat:
    """Replays recorded responses in order; per-key overrides replace one layer's output."""

    def __init__(
        self,
        entries: list[Mapping[str, object]],
        *,
        overrides: Mapping[str, RawCompletion] | None = None,
    ) -> None:
        self._queues: dict[str, deque[RawCompletion]] = defaultdict(deque)
        for entry in entries:
            key = str(entry.get("key", ""))
            response = entry.get("response")
            if isinstance(response, Mapping):
                self._queues[key].append(_completion_from_payload(response))
        self._overrides = dict(overrides or {})
        self.call_count = 0

    @classmethod
    def load(
        cls, path: Path, *, overrides: Mapping[str, RawCompletion] | None = None
    ) -> ReplayChat:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            raise ValueError("invalid fixture format: entries must be a list")
        return cls(entries, overrides=overrides)

    @staticmethod
    def entry_key(*, model: str, prompt: str) -> str:
        return _make_key(model, [{"role": "user", "content": prompt}])

    async def __call__(self, **kwargs: Any) -> RawCompletion:
        self.call_count += 1
        model = str(kwargs.get("model", ""))
        key = _make_key(model, kwargs.get("messages"))
        override = self._overrides.get(key)
        if override is not None:
            return override
        queue = self._queues.get(key)
        if not queue:
            raise LookupError(f"no recorded response for {key}")
        return queue.popleft()


__all__ = ["RecordingChat", "ReplayChat"]
