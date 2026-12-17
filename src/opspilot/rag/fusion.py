"""Reciprocal Rank Fusion and rerankers (TM-UT-14; design 10 §7.3)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from opspilot.rag.schemas import ChunkHit
from opspilot.rag.text import query_terms


class Reranker(Protocol):
    async def rerank(
        self,
        query: str,
        hits: Sequence[ChunkHit],
        limit: int,
    ) -> list[ChunkHit]: ...


def rrf_merge(rankings: Sequence[Sequence[ChunkHit]], *, k: int = 60) -> list[ChunkHit]:
    """Fuse ranked lists with RRF: score = sum(1 / (k + rank)), rank is 1-based."""
    scores: dict[str, float] = {}
    first_hit: dict[str, ChunkHit] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (k + rank)
            first_hit.setdefault(hit.chunk_id, hit)
    ordered_ids = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))
    return [
        first_hit[chunk_id].model_copy(update={"score": scores[chunk_id]})
        for chunk_id in ordered_ids
    ]


class LexicalReranker:
    """Deterministic offline reranker (token coverage), injected behind the Reranker Protocol."""

    async def rerank(
        self,
        query: str,
        hits: Sequence[ChunkHit],
        limit: int,
    ) -> list[ChunkHit]:
        terms = query_terms(query)
        rescored: list[tuple[int, ChunkHit]] = []
        for hit in hits:
            text = f"{hit.heading_path} {hit.context_header or ''} {hit.content}".lower()
            overlap = sum(1 for term in terms if term in text)
            score = overlap / len(terms) if terms else 0.0
            rescored.append((overlap, hit.model_copy(update={"score": score})))
        rescored.sort(key=lambda item: (-item[1].score, item[1].chunk_id))
        return [hit for _, hit in rescored[:limit]]
