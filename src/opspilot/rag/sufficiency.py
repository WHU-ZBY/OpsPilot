"""Sufficiency gate: relevance is not sufficiency; default fail-safe (TM-UT-16)."""

from __future__ import annotations

from collections.abc import Sequence

from opspilot.rag.schemas import RetrievedDoc, Sufficiency
from opspilot.rag.text import query_terms


def assess_sufficiency(
    query: str,
    docs: Sequence[RetrievedDoc],
    *,
    min_coverage: float = 1.0,
) -> Sufficiency:
    """Return sufficient only when retrieved docs cover the required query terms.

    Missing docs/terms or any uncertainty yields insufficient (fail-safe).
    """
    terms = query_terms(query)
    if not terms or not docs:
        return "insufficient"
    effective_min = min_coverage if min_coverage > 0 else 1.0
    corpus = " ".join(f"{doc.heading_path} {doc.content}" for doc in docs).lower()
    matched = sum(1 for term in terms if term in corpus)
    coverage = matched / len(terms)
    if coverage >= effective_min:
        return "sufficient"
    return "insufficient"
