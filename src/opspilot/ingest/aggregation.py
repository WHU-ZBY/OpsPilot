"""Jaccard label-similarity aggregation into incidents (design 08 §7.3)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from opspilot.models import AlertEvent


@dataclass(frozen=True)
class IncidentProfile:
    """Label token set of an open incident, used for similarity matching."""

    incident_id: str
    tokens: frozenset[str]


def tokens_for(service: str, labels: Mapping[str, str]) -> frozenset[str]:
    tokens = {f"service={service}"}
    tokens.update(f"{key}={value}" for key, value in labels.items())
    return frozenset(tokens)


def alert_tokens(alert: AlertEvent) -> frozenset[str]:
    return tokens_for(alert.service, alert.labels)


def jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    if not left and not right:
        return 0.0
    union = left | right
    if not union:
        return 0.0
    return len(left & right) / len(union)


class Aggregator:
    """Matches an alert to the most similar open incident above a Jaccard threshold."""

    def __init__(self, threshold: float = 0.5) -> None:
        if not 0 < threshold <= 1:
            raise ValueError("threshold must be in (0, 1]")
        self.threshold = threshold

    def match(self, alert: AlertEvent, profiles: Sequence[IncidentProfile]) -> str | None:
        tokens = alert_tokens(alert)
        best_id: str | None = None
        best_score = -1.0
        for profile in profiles:
            score = jaccard(tokens, profile.tokens)
            if score >= self.threshold and score > best_score:
                best_score = score
                best_id = profile.incident_id
        return best_id


__all__ = ["Aggregator", "IncidentProfile", "alert_tokens", "jaccard", "tokens_for"]
