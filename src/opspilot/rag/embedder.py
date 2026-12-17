"""Local deterministic embedder for offline demos/tests; production can inject another Embedder."""

from __future__ import annotations

import hashlib
import math
from typing import Protocol

from opspilot.rag.text import tokenize


class Embedder(Protocol):
    async def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    """Signed-hash bag-of-tokens embedding (no external service)."""

    def __init__(self, dim: int = 64) -> None:
        self._dim = dim

    async def embed(self, text: str) -> list[float]:
        vector = [0.0] * self._dim
        for token in tokenize(text):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:4], "big") % self._dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[bucket] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            return vector
        return [round(value / norm, 8) for value in vector]
