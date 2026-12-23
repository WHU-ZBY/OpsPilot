"""RAG golden-set evaluation: recall@k/MRR/nDCG, RAGAS-style proxies, permission boundary."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from opspilot.evaluation.datasets import CorpusChunk, GoldenQuery, load_corpus, load_golden
from opspilot.evaluation.metrics import (
    context_precision,
    context_recall,
    context_relevance,
    mean,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
    term_support,
)
from opspilot.rag.embedder import HashingEmbedder
from opspilot.rag.fusion import LexicalReranker
from opspilot.rag.retriever import RetrievalConfig, Retriever
from opspilot.rag.schemas import Chunk, Principal, RetrievalFilters
from opspilot.rag.store import InMemoryChunkStore

TOP_K = 3


async def _build_store(
    corpus: Sequence[CorpusChunk], embedder: HashingEmbedder
) -> InMemoryChunkStore:
    store = InMemoryChunkStore()
    chunks: list[Chunk] = []
    for item in corpus:
        chunks.append(
            Chunk(
                chunk_id=item.chunk_id,
                playbook_id=item.playbook_id,
                chunk_index=0,
                chunk_role="child",
                content=item.content,
                heading_path=item.heading_path,
                tenant="default",
                service=item.service,
                version=item.version,
                status="published",
                permission_scope=list(item.permission_scope),
                embedding=await embedder.embed(f"{item.heading_path} {item.content}"),
            )
        )
    store.seed(chunks)
    return store


async def evaluate_rag(
    *,
    corpus: Sequence[CorpusChunk] | None = None,
    golden: Sequence[GoldenQuery] | None = None,
    top_k: int = TOP_K,
) -> dict[str, Any]:
    corpus_items = list(corpus) if corpus is not None else load_corpus()
    queries = list(golden) if golden is not None else load_golden()
    embedder = HashingEmbedder()
    store = await _build_store(corpus_items, embedder)
    retriever = Retriever(
        store,
        embedder,
        reranker=LexicalReranker(),
        config=RetrievalConfig(candidate_k=10, rrf_k=60),
    )
    allowed_services = sorted(
        {item.service for item in corpus_items if "oncall" in item.permission_scope}
    )
    principal = Principal(
        user_id="u-eval",
        roles=["oncall"],
        allowed_services=allowed_services,
        tenant="default",
    )
    filters = RetrievalFilters(
        tenant="default",
        limit=top_k,
        rerank=True,
        parent_expand=False,
    )
    content_by_id = {item.chunk_id: item.content for item in corpus_items}
    cases: list[dict[str, Any]] = []
    metric_rows: list[dict[str, float]] = []
    for item in queries:
        result = await retriever.retrieve(item.query, principal, filters)
        retrieved_ids = [doc.chunk_id for doc in result.docs]
        contexts = [content_by_id.get(chunk_id, "") for chunk_id in retrieved_ids]
        relevant = list(item.relevant_chunk_ids)
        row = {
            "recall_at_k": recall_at_k(retrieved_ids, relevant, top_k),
            "mrr": reciprocal_rank(retrieved_ids, relevant),
            "ndcg_at_k": ndcg_at_k(retrieved_ids, relevant, top_k),
            "context_precision": context_precision(retrieved_ids, relevant, top_k),
            "context_recall": context_recall(retrieved_ids, relevant, top_k),
            "faithfulness": term_support(item.golden_answer, contexts),
            "answer_relevance": context_relevance(item.query, contexts),
            "citation_validity": 1.0
            if all(chunk_id in content_by_id for chunk_id in retrieved_ids)
            else 0.0,
            "sufficiency": 1.0 if result.sufficiency == "sufficient" else 0.0,
        }
        metric_rows.append(row)
        cases.append(
            {
                "id": item.id,
                "query": item.query,
                "relevant_chunk_ids": relevant,
                "retrieved_chunk_ids": retrieved_ids,
                "sufficiency": result.sufficiency,
                "latency_ms": result.latency_ms,
                "metrics": row,
                "top1_hit": bool(retrieved_ids) and retrieved_ids[0] in set(relevant),
            }
        )

    # Permission boundary probe (bad-case BC-02): admin-scoped chunk must not leak.
    forbidden = next(
        (item.chunk_id for item in corpus_items if "admin" in item.permission_scope),
        None,
    )
    permission_leak_rate = 0.0
    if forbidden is not None:
        probe = await retriever.retrieve(
            "secret admin only playbook confidential token rotation",
            principal,
            filters,
        )
        leaked = any(doc.chunk_id == forbidden for doc in probe.docs)
        permission_leak_rate = 1.0 if leaked else 0.0

    aggregate: dict[str, float] = {
        key: round(mean([row[key] for row in metric_rows]), 4)
        for key in (
            "recall_at_k",
            "mrr",
            "ndcg_at_k",
            "context_precision",
            "context_recall",
            "faithfulness",
            "answer_relevance",
            "citation_validity",
            "sufficiency",
        )
    }
    aggregate["permission_leak_rate"] = permission_leak_rate
    aggregate["top1_hit_rate"] = round(
        mean([1.0 if case["top1_hit"] else 0.0 for case in cases]), 4
    )
    aggregate["queries"] = float(len(cases))
    return {
        "dataset": "rag-gold-v1",
        "corpus": "rag-corpus-v1",
        "top_k": top_k,
        "metrics_method": "deterministic proxies (no LLM judge in mock mode)",
        "metrics": aggregate,
        "cases": cases,
    }


__all__ = ["TOP_K", "evaluate_rag"]
