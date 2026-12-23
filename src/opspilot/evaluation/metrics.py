"""Evaluation metrics: retrieval (recall@k/MRR/nDCG), RAGAS-style proxies and task metrics."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def recall_at_k(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    if not relevant:
        return 1.0
    relevant_set = set(relevant)
    return len(set(retrieved[:k]) & relevant_set) / len(relevant_set)


def reciprocal_rank(retrieved: Sequence[str], relevant: Sequence[str]) -> float:
    relevant_set = set(relevant)
    for rank, item in enumerate(retrieved, start=1):
        if item in relevant_set:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    if not relevant:
        return 1.0
    relevant_set = set(relevant)
    dcg = 0.0
    for index, item in enumerate(retrieved[:k]):
        if item in relevant_set:
            dcg += 1.0 / math.log2(index + 2)
    ideal = sum(1.0 / math.log2(index + 2) for index in range(min(k, len(relevant_set))))
    return dcg / ideal if ideal > 0 else 0.0


def context_precision(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    top = retrieved[:k]
    if not top:
        return 0.0
    relevant_set = set(relevant)
    return sum(1 for item in top if item in relevant_set) / len(top)


def context_recall(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    return recall_at_k(retrieved, relevant, k)


def term_support(reference: str, contexts: Sequence[str]) -> float:
    """Fraction of reference terms present in context (deterministic faithfulness proxy)."""
    reference_terms = set(tokens(reference))
    if not reference_terms:
        return 1.0
    context_text = " ".join(contexts).lower()
    matched = sum(1 for term in reference_terms if term in context_text)
    return matched / len(reference_terms)


def context_relevance(query: str, contexts: Sequence[str]) -> float:
    """Overlap between query terms and retrieved context (deterministic relevance proxy)."""
    query_terms = set(tokens(query))
    if not query_terms:
        return 0.0
    context_text = " ".join(contexts).lower()
    matched = sum(1 for term in query_terms if term in context_text)
    return matched / len(query_terms)


def normalize_text(text: str) -> str:
    return " ".join(tokens(text))


def root_cause_matches(prediction: str, ground_truth: str) -> bool:
    left = normalize_text(prediction)
    right = normalize_text(ground_truth)
    if not left or not right:
        return False
    return left == right or right in left or left in right


def mean(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)


__all__ = [
    "context_precision",
    "context_recall",
    "context_relevance",
    "mean",
    "ndcg_at_k",
    "normalize_text",
    "recall_at_k",
    "reciprocal_rank",
    "root_cause_matches",
    "term_support",
    "tokens",
]
