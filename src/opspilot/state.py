"""Agent runtime state and reducers (scaffold; see docs/设计文档/04-Agent运行时设计.md)."""

from __future__ import annotations

import operator
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, Field


class Evidence(BaseModel):
    """A grounded evidence item (doc 04 §2.5)."""

    evidence_id: str
    source_type: Literal["log", "metric", "topology", "git", "playbook"]
    source_ref: str
    snippet: str = Field(max_length=512)
    ts: datetime
    confidence: float = Field(ge=0, le=1)
    agent: Literal["logs", "metrics", "dispatcher"]
    payload_ref: str | None = None


def merge_evidence(left: Sequence[Evidence], right: Sequence[Evidence]) -> list[Evidence]:
    """Deduplicate by evidence_id, order by ts asc, cap 200 (doc 04 §2.2)."""
    by_id: dict[str, Evidence] = {e.evidence_id: e for e in left}
    for e in right:
        by_id.setdefault(e.evidence_id, e)
    merged = sorted(by_id.values(), key=lambda e: e.ts)
    if len(merged) > 200:
        merged = sorted(merged, key=lambda e: (e.confidence, e.ts), reverse=True)[:200]
    return merged


def merge_sources(left: Sequence[str], right: Sequence[str]) -> list[str]:
    """Union of source names (doc 04 §2.2)."""
    return sorted(set(left) | set(right))


IncidentStatus = Literal[
    "triage",
    "investigating",
    "diagnosed",
    "awaiting_approval",
    "executing",
    "verifying",
    "done",
    "escalated",
    "failed",
]


class IncidentState(TypedDict, total=False):
    """Subset of the incident state used by the scaffold (doc 04 §2.2)."""

    incident_id: str
    thread_id: str
    alert_ids: list[str]
    state_version: int
    evidence: Annotated[list[Evidence], merge_evidence]
    investigation_rounds: Annotated[int, operator.add]
    token_spent: Annotated[int, operator.add]
    degraded_sources: Annotated[list[str], merge_sources]
    status: IncidentStatus
