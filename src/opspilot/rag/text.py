"""Tokenization helpers shared by retrieval, sufficiency checks, and embedding."""

from __future__ import annotations

import re

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[一-鿿]+", re.IGNORECASE)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "be",
        "by",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "should",
        "that",
        "the",
        "to",
        "we",
        "what",
        "why",
        "with",
    }
)


def tokenize(text: str) -> list[str]:
    return [token.lower() for token in _TOKEN_PATTERN.findall(text)]


def query_terms(query: str) -> list[str]:
    seen: dict[str, None] = {}
    for token in tokenize(query):
        if token in _STOPWORDS:
            continue
        if len(token) < 2 and not token.isdigit():
            continue
        seen.setdefault(token, None)
    return list(seen)


def rewrite_query(query: str, service: str | None = None) -> str:
    """Normalize whitespace and enrich with the service filter when missing."""
    rewritten = " ".join(query.split())
    if service and service.lower() not in rewritten.lower():
        rewritten = f"{rewritten} {service}".strip()
    return rewritten
