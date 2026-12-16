"""Diagnosis fusion, grounding validation and bounded replanning (T05; FR-4)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Self

import structlog
from pydantic import BaseModel, Field, model_validator

from opspilot.models import Hypothesis, NodeError
from opspilot.models.gateway import GatewayError, ModelGateway
from opspilot.settings import Settings, get_settings
from opspilot.state import IncidentState

logger = structlog.get_logger(__name__)

DiagnoseRoute = Literal["plan", "dispatcher", "escalated"]


class GroundingError(Exception):
    """Hypothesis cites evidence outside the collected evidence set (ERR_GROUNDING)."""

    code = "ERR_GROUNDING"


class HypothesisDraft(BaseModel):
    statement: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    evidence_ids: list[str] = Field(default_factory=list)


class DiagnoseDecision(BaseModel):
    """Structured diagnosis emitted by the diagnose model call."""

    hypotheses: list[HypothesisDraft] = Field(min_length=1)
    root_cause_index: int = Field(default=0, ge=0)
    need_more: bool = False

    @model_validator(mode="after")
    def _check_root_cause_index(self) -> Self:
        if self.root_cause_index >= len(self.hypotheses):
            raise ValueError("root_cause_index out of range")
        return self


@dataclass(frozen=True)
class DiagnoseConfig:
    confidence_threshold: float = 0.7
    max_rounds: int = 3
    token_budget: int = 24000


class Diagnoser:
    """Fuses evidence into ranked grounded hypotheses and enforces bounded replanning."""

    def __init__(
        self,
        gateway: ModelGateway,
        config: DiagnoseConfig | None = None,
    ) -> None:
        self._gateway = gateway
        self._config = config if config is not None else DiagnoseConfig()

    async def diagnose(self, state: IncidentState) -> IncidentState:
        incident_id = state.get("incident_id", "incident")
        previous_tokens = state.get("token_spent", 0)
        previous_version = state.get("plan_version", 0)
        attempt_round = previous_version + 1
        prompt = _build_diagnose_prompt(state, attempt_round)
        try:
            result = await self._gateway.structured_call(
                prompt,
                DiagnoseDecision,
                tier="diagnose",
                trace_id=f"trace-{incident_id}",
            )
        except GatewayError as exc:
            logger.warning(
                "diagnose_model_failed",
                incident_id=incident_id,
                code=exc.code,
                error=str(exc),
            )
            return {
                "token_spent": exc.tokens,
                "status": "escalated",
                "errors": [
                    NodeError(node="diagnose", kind=exc.code, message=str(exc))
                ],
            }

        decision = result.value
        total_tokens = previous_tokens + result.tokens
        evidence = state.get("evidence", [])
        known_ids = [item.evidence_id for item in evidence]
        root_index = decision.root_cause_index
        root_id = f"h-{attempt_round}-{root_index}"
        root_draft = decision.hypotheses[root_index]
        try:
            if not root_draft.evidence_ids:
                raise GroundingError("root cause must cite at least one evidence_id")
            hypotheses = _draft_hypotheses(decision, attempt_round)
            root_hypothesis = next(item for item in hypotheses if item.id == root_id)
            validate_grounding([root_hypothesis], known_ids)
        except GroundingError as exc:
            logger.warning(
                "diagnose_grounding_failed",
                incident_id=incident_id,
                error=str(exc),
            )
            return {
                "token_spent": result.tokens,
                "status": "escalated",
                "errors": [
                    NodeError(node="diagnose", kind=GroundingError.code, message=str(exc))
                ],
            }

        confidence = root_draft.confidence
        confident = (
            not decision.need_more
            and confidence >= self._config.confidence_threshold
        )
        rounds = state.get("investigation_rounds", 0)
        plan_version = attempt_round
        errors: list[NodeError] = []
        status: Literal["diagnosed", "escalated", "investigating"]
        root_status: Literal["candidate", "selected"]
        if confident:
            status = "diagnosed"
            root_status = "selected"
        elif rounds >= self._config.max_rounds or total_tokens >= self._config.token_budget:
            status = "escalated"
            root_status = "candidate"
            errors.append(
                NodeError(
                    node="diagnose",
                    kind="WARN_LOWCONF",
                    message=(
                        f"low confidence {confidence:.2f}; rounds={rounds}; "
                        f"token_spent={total_tokens}"
                    ),
                )
            )
            logger.warning(
                "diagnose_escalated",
                incident_id=incident_id,
                confidence=confidence,
                rounds=rounds,
                token_spent=total_tokens,
            )
        else:
            status = "investigating"
            root_status = "candidate"
            errors.append(
                NodeError(
                    node="diagnose",
                    kind="WARN_LOWCONF",
                    message=(
                        f"low confidence {confidence:.2f}; "
                        f"replan round {attempt_round}"
                    ),
                )
            )
            logger.info(
                "diagnose_replan",
                incident_id=incident_id,
                confidence=confidence,
                rounds=rounds,
                token_spent=total_tokens,
                plan_version=plan_version,
            )

        known_set = set(known_ids)
        final_new: list[Hypothesis] = []
        for item in hypotheses:
            if item.id == root_id:
                final_new.append(item.model_copy(update={"status": root_status}))
            elif any(eid not in known_set for eid in item.evidence_ids):
                final_new.append(item.model_copy(update={"status": "rejected"}))
            else:
                final_new.append(item)
        previous_hypotheses = list(state.get("hypotheses", []))
        previous_ids = {item.id for item in previous_hypotheses}
        final_hypotheses = [
            *previous_hypotheses,
            *(item for item in final_new if item.id not in previous_ids),
        ]
        final_hypotheses.sort(key=lambda item: (-item.confidence, item.id))
        root_cause = next(item for item in final_hypotheses if item.id == root_id)
        updates: IncidentState = {
            "hypotheses": final_hypotheses,
            "root_cause": root_cause,
            "confidence": root_cause.confidence,
            "plan_version": plan_version,
            "token_spent": result.tokens,
            "status": status,
        }
        if errors:
            updates["errors"] = errors
        return updates

    def route(self, state: IncidentState) -> DiagnoseRoute:
        status = state.get("status", "investigating")
        if status == "diagnosed":
            return "plan"
        if status == "escalated":
            return "escalated"
        return "dispatcher"


def default_diagnoser(settings: Settings | None = None) -> Diagnoser:
    cfg = settings if settings is not None else get_settings()
    return Diagnoser(
        gateway=ModelGateway(cfg),
        config=DiagnoseConfig(
            confidence_threshold=cfg.diagnose_confidence_threshold,
            max_rounds=cfg.diagnose_max_rounds,
            token_budget=cfg.diagnose_token_budget,
        ),
    )


def validate_grounding(
    hypotheses: Sequence[Hypothesis],
    evidence_ids: Sequence[str],
) -> None:
    known = set(evidence_ids)
    for hypothesis in hypotheses:
        missing = [
            evidence_id
            for evidence_id in hypothesis.evidence_ids
            if evidence_id not in known
        ]
        if missing:
            raise GroundingError(
                f"hypothesis {hypothesis.id} cites unknown evidence_id: {missing}"
            )


def _draft_hypotheses(
    decision: DiagnoseDecision,
    round_no: int,
) -> list[Hypothesis]:
    return [
        Hypothesis(
            id=f"h-{round_no}-{index}",
            statement=draft.statement,
            confidence=draft.confidence,
            evidence_ids=list(draft.evidence_ids),
            status="candidate",
            round=round_no,
        )
        for index, draft in enumerate(decision.hypotheses)
    ]


def _build_diagnose_prompt(state: IncidentState, attempt_round: int) -> str:
    evidence_payload = [
        {
            "evidence_id": item.evidence_id,
            "source_type": item.source_type,
            "source_ref": item.source_ref,
            "snippet": item.snippet,
            "ts": item.ts.isoformat(),
            "confidence": item.confidence,
        }
        for item in state.get("evidence", [])
    ]
    triage = state.get("triage")
    triage_text = triage.model_dump_json() if triage is not None else "null"
    context = state.get("context")
    context_summary = context.summary if context is not None else ""
    return (
        "你是 OpsPilot 的诊断 Agent. 依据证据融合假设并给出根因置信度.\n"
        f"事故 ID: {state.get('incident_id', '')}\n"
        f"诊断轮次: {attempt_round}\n"
        f"降噪结果: {triage_text}\n"
        f"上下文摘要: {context_summary}\n"
        f"证据列表:\n{json.dumps(evidence_payload, ensure_ascii=False)}\n"
        "仅输出 DiagnoseDecision JSON: hypotheses 按置信度排序, "
        "每个假设必须引用证据列表中的 evidence_id; "
        "root_cause_index 指向根因假设下标; 证据不足时 need_more=true."
    )


__all__ = [
    "DiagnoseConfig",
    "DiagnoseDecision",
    "DiagnoseRoute",
    "Diagnoser",
    "GroundingError",
    "HypothesisDraft",
    "default_diagnoser",
    "validate_grounding",
]
