"""Domain data contracts for the agent runtime (design 04 §2, 11 §6.2; interface 7.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SourceType = Literal["log", "metric", "topology", "git", "playbook"]
AgentName = Literal["logs", "metrics", "dispatcher"]
RiskLevel = Literal["L0", "L1", "L2"]
Severity = Literal["critical", "warning", "info"]


class Evidence(BaseModel):
    """A grounded evidence item (design 04 §2.5; interface 7.2)."""

    evidence_id: str
    source_type: SourceType
    source_ref: str
    snippet: str = Field(max_length=512)
    ts: datetime
    confidence: float = Field(ge=0, le=1)
    agent: AgentName
    payload_ref: str | None = None


class TriageResult(BaseModel):
    """Noise/validity verdict produced by the triage node."""

    is_noise: bool
    severity: Severity
    rationale: str = ""
    confidence: float = Field(default=0.5, ge=0, le=1)


class Hypothesis(BaseModel):
    """A ranked root-cause hypothesis (interface 7.2)."""

    id: str
    statement: str
    confidence: float = Field(ge=0, le=1)
    evidence_ids: list[str] = Field(default_factory=list)
    status: Literal["candidate", "selected", "rejected"] = "candidate"
    round: int = 1


class ActionPlan(BaseModel):
    """A structured remediation plan with risk grade (interface 7.2)."""

    action_id: str = Field(min_length=1)
    params: dict[str, str] = Field(default_factory=dict)
    risk_level: RiskLevel
    dry_run_ok: bool = False
    status: Literal["draft", "gated", "approved", "executed", "reverted"] = "draft"
    plan_version: int = 1


class ApprovalDecision(BaseModel):
    """A human (or auto) approval decision (design 11 §6.2)."""

    action: Literal["approve", "edit", "reject", "escalate"]
    by: str
    ts: datetime
    edits: dict[str, str] | None = None


class ContextState(BaseModel):
    """Compacted context kept within a token budget (design 04 §2.5)."""

    token_budget: int
    retained: dict[str, str] = Field(default_factory=dict)
    summary: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    payload_refs: list[str] = Field(default_factory=list)
    compaction_count: int = 0


class ExecutionResult(BaseModel):
    """Outcome of an idempotent execution attempt (interface 7.2)."""

    status: Literal["succeeded", "failed", "rolled_back", "skipped"]
    action_id: str
    attempt: int = 1
    result: dict[str, object] = Field(default_factory=dict)
    idempotency_key: str | None = None


class VerificationResult(BaseModel):
    """Post-execution recovery verification outcome."""

    status: Literal["recovered", "failed", "unknown"]
    detail: str = ""


class NodeError(BaseModel):
    """A structured (never bare-except) error captured during a run."""

    node: str
    message: str
    kind: str = "error"


class RetrospectiveReport(BaseModel):
    """Final retrospective report built by finalize (FR-9; design 04 §3.2)."""

    incident_id: str
    thread_id: str = ""
    status: Literal["done", "escalated", "failed"]
    summary: str
    root_cause: Hypothesis | None = None
    confidence: float = Field(default=0.0, ge=0, le=1)
    evidence_ids: list[str] = Field(default_factory=list)
    evidence_sources: list[str] = Field(default_factory=list)
    plan: ActionPlan | None = None
    approval: ApprovalDecision | None = None
    execution: ExecutionResult | None = None
    verification: VerificationResult | None = None
    errors: list[NodeError] = Field(default_factory=list)
    memory_refs: list[str] = Field(default_factory=list)
    audit_ref: str | None = None
    generated_at: datetime


def plan_id_for(incident_id: str, plan_version: int) -> str:
    """Deterministic plan identifier tying plans/approvals/executions to a version."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"opspilot:plan:{incident_id}:{plan_version}"))


__all__ = [
    "ActionPlan",
    "AgentName",
    "ApprovalDecision",
    "ContextState",
    "Evidence",
    "ExecutionResult",
    "Hypothesis",
    "NodeError",
    "RetrospectiveReport",
    "RiskLevel",
    "Severity",
    "SourceType",
    "TriageResult",
    "VerificationResult",
    "plan_id_for",
]
