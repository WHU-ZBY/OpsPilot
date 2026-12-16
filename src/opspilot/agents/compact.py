"""Context compaction with structured retention and payload pointers (T05; FR-13)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import structlog

from opspilot.models import ContextState, Evidence, NodeError
from opspilot.settings import Settings, get_settings
from opspilot.state import IncidentState

logger = structlog.get_logger(__name__)

_RETAINED_KEYS: tuple[str, ...] = ("goal", "constraints", "open_items")
_PAYLOAD_REF_PREFIX = "blob://evidence/"
_RAW_SNIPPET_MIN_LENGTH = 32


class ContextValidationError(Exception):
    """Compacted context lost a retained constraint or evidence pointer (ERR_INVALID)."""

    code = "ERR_INVALID"


@dataclass(frozen=True)
class CompactionConfig:
    token_budget: int = 12000
    threshold: float = 0.8


class ContextCompactor:
    """Builds a slim ContextState (summary + pointers), never copying raw evidence text."""

    def __init__(self, config: CompactionConfig | None = None) -> None:
        self._config = config if config is not None else CompactionConfig()

    def compact(self, state: IncidentState) -> IncidentState:
        evidence = state.get("evidence", [])
        previous_context = state.get("context")
        previous_count = (
            previous_context.compaction_count if previous_context is not None else 0
        )
        estimated = estimate_context_tokens(state)
        triggered = estimated >= self._config.token_budget * self._config.threshold
        compaction_count = previous_count + (1 if triggered else 0)
        context = self._build_context(state, compaction_count)
        try:
            validate_context(context, evidence)
        except ContextValidationError as exc:
            logger.warning(
                "context_validation_failed",
                incident_id=state.get("incident_id"),
                error=str(exc),
            )
            return {
                "status": "escalated",
                "errors": [
                    NodeError(
                        node="compact",
                        kind=ContextValidationError.code,
                        message=str(exc),
                    )
                ],
            }
        if triggered:
            logger.info(
                "context_compacted",
                incident_id=state.get("incident_id"),
                estimated_tokens=estimated,
                token_budget=self._config.token_budget,
                compaction_count=compaction_count,
            )
        return {"context": context}

    def route(self, state: IncidentState) -> Literal["diagnose", "escalated"]:
        if state.get("status") == "escalated":
            return "escalated"
        return "diagnose"

    def _build_context(self, state: IncidentState, compaction_count: int) -> ContextState:
        incident_id = state.get("incident_id", "incident")
        evidence = state.get("evidence", [])
        triage = state.get("triage")
        degraded = state.get("degraded_sources", [])
        goal = f"定位事故 {incident_id} 根因并生成处置方案"
        if triage is not None and triage.rationale:
            goal = f"定位事故 {incident_id} 根因: {triage.rationale}"
        source_types = sorted({item.source_type for item in evidence})
        top_confidence = max((item.confidence for item in evidence), default=0.0)
        summary = (
            f"已收集 {len(evidence)} 条证据; 来源: {','.join(source_types) or 'none'}; "
            f"降级源: {','.join(degraded) or 'none'}; 最高置信度: {top_confidence:.2f}"
        )
        evidence_ids = [item.evidence_id for item in evidence]
        return ContextState(
            token_budget=self._config.token_budget,
            retained={
                "goal": goal,
                "constraints": "只读调查; 写操作须经审批与沙箱",
                "open_items": "融合证据确认根因并生成处置方案",
            },
            summary=summary,
            evidence_ids=evidence_ids,
            payload_refs=[_payload_ref(eid) for eid in evidence_ids],
            compaction_count=compaction_count,
        )


def default_compactor(settings: Settings | None = None) -> ContextCompactor:
    cfg = settings if settings is not None else get_settings()
    return ContextCompactor(
        CompactionConfig(
            token_budget=cfg.context_token_budget,
            threshold=cfg.context_compaction_threshold,
        )
    )


def estimate_context_tokens(state: IncidentState) -> int:
    evidence = state.get("evidence", [])
    triage = state.get("triage")
    context = state.get("context")
    parts = [item.snippet for item in evidence]
    if triage is not None:
        parts.append(triage.rationale)
    if context is not None:
        parts.append(context.summary)
    text = "".join(parts)
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def validate_context(context: ContextState, evidence: Sequence[Evidence]) -> None:
    missing = [key for key in _RETAINED_KEYS if not context.retained.get(key, "").strip()]
    if missing:
        raise ContextValidationError(f"retained keys missing: {', '.join(missing)}")
    for item in evidence:
        if (
            len(item.snippet) >= _RAW_SNIPPET_MIN_LENGTH
            and item.snippet in context.summary
        ):
            raise ContextValidationError("summary leaks raw evidence text")
    expected_ids = [item.evidence_id for item in evidence]
    if context.evidence_ids != expected_ids:
        raise ContextValidationError("evidence_ids do not match collected evidence")
    expected_refs = [_payload_ref(eid) for eid in expected_ids]
    if context.payload_refs != expected_refs:
        raise ContextValidationError("payload_refs do not match evidence pointers")


def _payload_ref(evidence_id: str) -> str:
    return f"{_PAYLOAD_REF_PREFIX}{evidence_id}"


def resolve_payload_ref(state: IncidentState, ref: str) -> str | None:
    """Resolve a blob://evidence/<id> pointer back to the original evidence snippet."""
    if not ref.startswith(_PAYLOAD_REF_PREFIX):
        return None
    target_id = ref[len(_PAYLOAD_REF_PREFIX) :]
    for item in state.get("evidence", []):
        if item.evidence_id == target_id:
            return item.snippet
    return None


__all__ = [
    "CompactionConfig",
    "ContextCompactor",
    "ContextValidationError",
    "default_compactor",
    "estimate_context_tokens",
    "resolve_payload_ref",
    "validate_context",
]
