"""Online hybrid retriever: permission-first recall -> RRF -> rerank -> sufficiency -> expand."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

import structlog

from opspilot.observability.tracing import record_span
from opspilot.rag.embedder import Embedder
from opspilot.rag.fusion import LexicalReranker, Reranker, rrf_merge
from opspilot.rag.permissions import PermissionFilter, resolve_permission_filter
from opspilot.rag.schemas import (
    ChunkHit,
    Principal,
    RetrievalFilters,
    RetrievedDoc,
    RetrieveResult,
)
from opspilot.rag.store import RagStore
from opspilot.rag.sufficiency import assess_sufficiency
from opspilot.rag.text import rewrite_query

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class RetrievalConfig:
    candidate_k: int = 20
    rrf_k: int = 60
    rerank_timeout_s: float = 2.0
    sufficiency_min_coverage: float = 1.0


class Retriever:
    """Hybrid RAG retriever with fail-closed permissions and sufficiency gate (design 10 §7)."""

    def __init__(
        self,
        store: RagStore,
        embedder: Embedder,
        *,
        reranker: Reranker | None = None,
        config: RetrievalConfig | None = None,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._reranker = reranker if reranker is not None else LexicalReranker()
        self._config = config if config is not None else RetrievalConfig()

    async def retrieve(
        self,
        query: str,
        principal: Principal,
        filters: RetrievalFilters,
    ) -> RetrieveResult:
        started = time.perf_counter()
        started_at = datetime.now(UTC)
        predicate = resolve_permission_filter(principal, filters)
        rewritten = rewrite_query(query, filters.service)
        degraded = False
        raw_results: list[object] = list(
            await asyncio.gather(
                self._keyword_route(rewritten, predicate),
                self._vector_route(rewritten, predicate),
                return_exceptions=True,
            )
        )
        rankings: list[list[ChunkHit]] = []
        for route, outcome in zip(("keyword", "vector"), raw_results, strict=True):
            if isinstance(outcome, BaseException):
                degraded = True
                logger.warning(
                    "rag_recall_failed",
                    code="ERR_RECALL",
                    route=route,
                    error=str(outcome),
                )
                continue
            rankings.append(list(cast(Sequence[ChunkHit], outcome)))

        fused = rrf_merge(rankings, k=self._config.rrf_k)
        if filters.rerank and fused:
            ordered, rerank_degraded = await self._rerank(
                rewritten, fused, filters.limit
            )
            degraded = degraded or rerank_degraded
        else:
            ordered = fused[: filters.limit]

        candidate_docs = [_to_retrieved_doc(hit) for hit in ordered]
        sufficiency = assess_sufficiency(
            rewritten,
            candidate_docs,
            min_coverage=self._config.sufficiency_min_coverage,
        )
        docs = candidate_docs
        if sufficiency == "sufficient" and filters.parent_expand:
            docs, missing_parents = await expand_parents(
                ordered, self._store, predicate
            )
            if missing_parents:
                degraded = True
                logger.warning(
                    "rag_parent_missing",
                    code="WARN_PARENT",
                    parent_ids=missing_parents,
                )
        if not docs:
            logger.warning(
                "rag_empty",
                code="WARN_EMPTY",
                query=rewritten,
                top_k=filters.limit,
            )
        latency_ms = round((time.perf_counter() - started) * 1000)
        logger.info(
            "rag_retrieve",
            query=rewritten,
            rankings=[len(ranking) for ranking in rankings],
            fused=len(fused),
            docs=len(docs),
            sufficiency=sufficiency,
            top_k=filters.limit,
            degraded=degraded,
            latency_ms=latency_ms,
        )
        attrs: dict[str, object] = {
            "ops.rag.docs": len(docs),
            "ops.rag.sufficiency": sufficiency,
            "ops.rag.degraded": degraded,
            "ops.rag.latency_ms": latency_ms,
            "ops.rag.top_k": filters.limit,
        }
        if degraded:
            attrs["error.type"] = "ERR_RECALL"
        record_span(
            "rag.retrieve",
            "retrieval",
            attrs=attrs,
            start=started_at,
            end=datetime.now(UTC),
            status="error" if degraded else "ok",
            error="degraded retrieval" if degraded else None,
        )
        return RetrieveResult(
            docs=docs,
            sufficiency=sufficiency,
            top_k=filters.limit,
            latency_ms=latency_ms,
            degraded=degraded,
        )

    async def _keyword_route(
        self,
        query: str,
        predicate: PermissionFilter,
    ) -> list[ChunkHit]:
        return await self._store.keyword_search(
            query,
            predicate,
            self._config.candidate_k,
        )

    async def _vector_route(
        self,
        query: str,
        predicate: PermissionFilter,
    ) -> list[ChunkHit]:
        embedding = await self._embedder.embed(query)
        return await self._store.vector_search(
            embedding,
            predicate,
            self._config.candidate_k,
        )

    async def _rerank(
        self,
        query: str,
        fused: Sequence[ChunkHit],
        limit: int,
    ) -> tuple[list[ChunkHit], bool]:
        try:
            reranked = await asyncio.wait_for(
                self._reranker.rerank(query, fused, limit),
                timeout=self._config.rerank_timeout_s,
            )
        except Exception as exc:
            logger.warning(
                "rag_rerank_failed",
                code="WARN_RERANK",
                error=str(exc),
            )
            return list(fused[:limit]), True
        authorized = {hit.chunk_id: hit for hit in fused}
        safe: list[ChunkHit] = []
        seen: set[str] = set()
        dropped = 0
        for hit in reranked:
            original = authorized.get(hit.chunk_id)
            if original is None or hit.chunk_id in seen:
                dropped += 1
                continue
            seen.add(hit.chunk_id)
            safe.append(original.model_copy(update={"score": hit.score}))
        if dropped:
            logger.warning(
                "rag_permission_assertion_dropped",
                dropped=dropped,
            )
            if not safe:
                return list(fused[:limit]), True
        return safe[:limit], dropped > 0


async def expand_parents(
    hits: Sequence[ChunkHit],
    store: RagStore,
    predicate: PermissionFilter,
) -> tuple[list[RetrievedDoc], list[str]]:
    """Small-to-big expansion: child hits bring back parent content; missing parent falls back."""
    docs: list[RetrievedDoc] = []
    missing: list[str] = []
    seen_keys: set[str] = set()
    for hit in hits:
        content = hit.content
        heading_path = hit.heading_path
        if hit.parent_id is not None:
            parent = await store.get_parent(hit.parent_id, predicate)
            if parent is None:
                missing.append(hit.parent_id)
                key = f"chunk:{hit.chunk_id}"
            else:
                content = parent.content
                heading_path = parent.heading_path or hit.heading_path
                key = f"parent:{hit.parent_id}"
        else:
            key = f"chunk:{hit.chunk_id}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        docs.append(_to_retrieved_doc(hit, content=content, heading_path=heading_path))
    return docs, missing


def _to_retrieved_doc(
    hit: ChunkHit,
    *,
    content: str | None = None,
    heading_path: str | None = None,
) -> RetrievedDoc:
    return RetrievedDoc(
        chunk_id=hit.chunk_id,
        playbook_id=hit.playbook_id,
        parent_id=hit.parent_id,
        content=hit.content if content is None else content,
        heading_path=hit.heading_path if heading_path is None else heading_path,
        score=hit.score,
        source_type="playbook",
    )


__all__ = [
    "RetrievalConfig",
    "Retriever",
    "expand_parents",
]
