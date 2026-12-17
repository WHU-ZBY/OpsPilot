"""Planner: RAG-grounded plan generation and monotonic risk grading (T06; FR-5)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Literal

import structlog
from pydantic import BaseModel, Field

from opspilot.agents.risk import grade_plan_risk
from opspilot.models import ActionPlan, Evidence, NodeError, RiskLevel
from opspilot.models.gateway import (
    GatewayError,
    ModelGateway,
    StructuredOutputError,
)
from opspilot.rag.embedder import HashingEmbedder
from opspilot.rag.fusion import LexicalReranker
from opspilot.rag.permissions import RetrievalPermissionError
from opspilot.rag.retriever import RetrievalConfig, Retriever
from opspilot.rag.schemas import (
    Principal,
    RetrievalFilters,
    RetrievedDoc,
    RetrieveResult,
)
from opspilot.rag.store import AsyncpgSqlExecutor, PostgresRagStore
from opspilot.settings import Settings, get_settings
from opspilot.state import IncidentState

logger = structlog.get_logger(__name__)

PlanRoute = Literal["gate", "escalated"]


class PlanDecision(BaseModel):
    """Structured remediation decision emitted by the plan model call."""

    action_id: str = Field(min_length=1)
    params: dict[str, str] = Field(default_factory=dict)
    risk_level: RiskLevel = "L1"
    dry_run_ok: bool = True
    citations: list[str] = Field(default_factory=list)


class Planner:
    """Retrieves playbook context, generates an ActionPlan, and grades risk upwards only."""

    def __init__(
        self,
        gateway: ModelGateway,
        retriever: Retriever,
        principal: Principal,
        filters: RetrievalFilters | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._gateway = gateway
        self._retriever = retriever
        self._principal = principal
        self._filters = (
            filters
            if filters is not None
            else RetrievalFilters(tenant=principal.tenant)
        )
        self._clock = clock if clock is not None else _utc_now

    async def plan(self, state: IncidentState) -> IncidentState:
        incident_id = state.get("incident_id", "incident")
        root_cause = state.get("root_cause")
        if root_cause is None:
            logger.warning(
                "plan_missing_root_cause",
                code="ERR_PLAN",
                incident_id=incident_id,
            )
            return _escalate(
                "ERR_PLAN",
                "root cause is missing",
            )
        query = root_cause.statement
        try:
            retrieval = await self._retriever.retrieve(
                query,
                self._principal,
                self._filters,
            )
        except RetrievalPermissionError as exc:
            logger.warning(
                "plan_retrieval_denied",
                code=exc.code,
                incident_id=incident_id,
                error=str(exc),
            )
            return _escalate(exc.code, str(exc))
        playbook_evidence = [
            _doc_to_evidence(doc, incident_id, self._clock())
            for doc in retrieval.docs
        ]
        if retrieval.sufficiency == "insufficient":
            logger.warning(
                "plan_insufficient_evidence",
                code="WARN_INSUFF",
                incident_id=incident_id,
                docs=len(retrieval.docs),
            )
            return _escalate(
                "WARN_INSUFF",
                f"insufficient retrieval evidence; docs={len(retrieval.docs)}",
                evidence=playbook_evidence,
            )

        prompt = _build_plan_prompt(state, root_cause.model_dump_json(), retrieval)
        trace_id = f"trace-{incident_id}"
        try:
            result = await self._gateway.structured_call(
                prompt,
                PlanDecision,
                tier="plan",
                trace_id=trace_id,
            )
        except StructuredOutputError as exc:
            logger.warning(
                "plan_parse_failed",
                code="ERR_PLAN",
                incident_id=incident_id,
                error=str(exc),
            )
            return _escalate(
                "ERR_PLAN",
                str(exc),
                tokens=exc.tokens,
                evidence=playbook_evidence,
            )
        except GatewayError as exc:
            logger.warning(
                "plan_model_failed",
                code=exc.code,
                incident_id=incident_id,
                error=str(exc),
            )
            return _escalate(
                exc.code,
                str(exc),
                tokens=exc.tokens,
                evidence=playbook_evidence,
            )

        decision = result.value
        known_doc_ids = {doc.chunk_id for doc in retrieval.docs} | {
            doc.playbook_id for doc in retrieval.docs
        }
        unknown_citations = [
            citation for citation in decision.citations if citation not in known_doc_ids
        ]
        if unknown_citations:
            logger.warning(
                "plan_citation_rejected",
                code="ERR_PLAN",
                incident_id=incident_id,
                unknown=unknown_citations,
            )
            return _escalate(
                "ERR_PLAN",
                f"unknown citations: {unknown_citations}",
                tokens=result.tokens,
                evidence=playbook_evidence,
            )

        risk_level = grade_plan_risk(
            decision.action_id,
            decision.risk_level,
            previous=state.get("risk_level"),
        )
        action_plan = ActionPlan(
            action_id=decision.action_id,
            params=dict(decision.params),
            risk_level=risk_level,
            dry_run_ok=decision.dry_run_ok,
            plan_version=state.get("plan_version", 1),
        )
        logger.info(
            "plan_generated",
            incident_id=incident_id,
            action_id=decision.action_id,
            risk_level=risk_level,
            citations=decision.citations,
            docs=len(retrieval.docs),
        )
        return {
            "plan": action_plan,
            "risk_level": risk_level,
            "status": "awaiting_approval" if risk_level != "L0" else "diagnosed",
            "token_spent": result.tokens,
            "evidence": playbook_evidence,
        }

    def route(self, state: IncidentState) -> PlanRoute:
        if state.get("status") == "escalated":
            return "escalated"
        return "gate"


def default_planner(
    settings: Settings | None = None,
    *,
    retriever: Retriever | None = None,
) -> Planner:
    cfg = settings if settings is not None else get_settings()
    principal = Principal(
        user_id=cfg.rag_principal_user_id,
        roles=list(cfg.rag_principal_roles),
        allowed_services=list(cfg.rag_allowed_services),
        tenant=cfg.rag_tenant,
    )
    filters = RetrievalFilters(
        tenant=cfg.rag_tenant,
        limit=cfg.rag_top_k,
        rerank=cfg.rag_rerank,
        parent_expand=cfg.rag_parent_expand,
    )
    if retriever is None:
        store = PostgresRagStore(AsyncpgSqlExecutor(cfg.database_url))
        retriever = Retriever(
            store,
            HashingEmbedder(),
            reranker=LexicalReranker(),
            config=RetrievalConfig(
                candidate_k=cfg.rag_candidate_k,
                rrf_k=cfg.rag_rrf_k,
                rerank_timeout_s=cfg.rag_rerank_timeout_s,
                sufficiency_min_coverage=cfg.rag_sufficiency_min_coverage,
            ),
        )
    return Planner(ModelGateway(cfg), retriever, principal, filters)


def _escalate(
    kind: str,
    message: str,
    *,
    tokens: int | None = None,
    evidence: Sequence[Evidence] | None = None,
) -> IncidentState:
    updates: IncidentState = {
        "status": "escalated",
        "errors": [NodeError(node="plan", kind=kind, message=message)],
    }
    if tokens is not None:
        updates["token_spent"] = tokens
    if evidence:
        updates["evidence"] = list(evidence)
    return updates


def _doc_to_evidence(doc: RetrievedDoc, incident_id: str, ts: datetime) -> Evidence:
    source_ref = f"playbook://{doc.playbook_id}/{doc.chunk_id}"
    digest = hashlib.sha1(
        f"{incident_id}|playbook|{doc.playbook_id}|{doc.chunk_id}".encode()
    ).hexdigest()
    return Evidence(
        evidence_id=f"ev-{digest[:12]}",
        source_type="playbook",
        source_ref=source_ref,
        snippet=doc.content[:512],
        ts=ts,
        confidence=min(1.0, max(0.0, doc.score)),
        agent="dispatcher",
        payload_ref=f"blob://playbook/{doc.playbook_id}/{doc.chunk_id}",
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _build_plan_prompt(
    state: IncidentState,
    root_cause_json: str,
    retrieval: RetrieveResult,
) -> str:
    docs_payload = [
        _doc_payload(doc) for doc in retrieval.docs
    ]
    context = state.get("context")
    retained = context.retained if context is not None else {}
    return (
        "你是 OpsPilot 的规划 Agent. 依据检索到的 Playbook 生成结构化处置方案.\n"
        f"事故 ID: {state.get('incident_id', '')}\n"
        f"方案版本: {state.get('plan_version', 1)}\n"
        f"根因假设: {root_cause_json}\n"
        f"约束: {json.dumps(retained, ensure_ascii=False)}\n"
        f"检索文档:\n{json.dumps(docs_payload, ensure_ascii=False)}\n"
        "仅输出 PlanDecision JSON: action_id, params, risk_level, dry_run_ok, citations; "
        "citations 只能引用检索文档的 chunk_id 或 playbook_id."
    )


def _doc_payload(doc: RetrievedDoc) -> dict[str, object]:
    return {
        "chunk_id": doc.chunk_id,
        "playbook_id": doc.playbook_id,
        "heading_path": doc.heading_path,
        "content": doc.content,
        "score": doc.score,
    }


__all__ = [
    "PlanDecision",
    "PlanRoute",
    "Planner",
    "default_planner",
]
