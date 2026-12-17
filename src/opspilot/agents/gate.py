"""HITL gate: interrupt/resume approvals and edit revalidation (design 11; 04 §3.7)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal

from langgraph.types import interrupt
from pydantic import ValidationError

from opspilot.agents.risk import grade_plan_risk
from opspilot.models import ActionPlan, ApprovalDecision, NodeError, RiskLevel
from opspilot.state import IncidentState

GateRoute = Literal["execute", "apply_edit", "finalize"]

_ACTION_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PARAM_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PARAMS_PREFIX = "params."


class EditValidationError(ValueError):
    """An approval edit patch failed schema validation (mapped to ERR_EDIT)."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _approved(plan: ActionPlan, approval: ApprovalDecision) -> IncidentState:
    return {
        "plan": plan.model_copy(update={"status": "approved"}),
        "approval": approval,
        "status": "executing",
    }


def gate(state: IncidentState) -> IncidentState:
    """Suspend L1/L2 plans for a human decision; L0 plans auto-approve.

    No side effects are allowed before ``interrupt()``: LangGraph re-runs this node from
    the top on every resume (design 04 §3.7).
    """
    plan = state.get("plan")
    risk = state.get("risk_level")
    if plan is None:
        return {
            "approval": None,
            "status": "failed",
            "errors": [NodeError(node="gate", kind="ERR_GATE", message="plan is missing")],
        }
    if risk in (None, "L0"):
        return _approved(plan, ApprovalDecision(action="approve", by="auto", ts=_utc_now()))
    payload = {
        "plan": plan.model_dump(mode="json"),
        "risk": risk,
        "plan_version": state.get("plan_version", plan.plan_version),
    }
    resumed = interrupt(payload, response_schema=ApprovalDecision)
    decision = (
        resumed
        if isinstance(resumed, ApprovalDecision)
        else ApprovalDecision.model_validate(resumed)
    )
    if decision.action == "approve":
        return _approved(plan, decision)
    if decision.action == "edit":
        return {"approval": decision, "status": "awaiting_approval"}
    if decision.action == "reject":
        return {"approval": decision, "status": "done"}
    return {"approval": decision, "status": "escalated"}


def route_gate(state: IncidentState) -> GateRoute:
    if state.get("status") == "failed":
        return "finalize"
    approval = state.get("approval")
    if approval is None:
        return "execute"
    if approval.action == "edit":
        return "apply_edit"
    if approval.action in ("reject", "escalate"):
        return "finalize"
    return "execute"


def build_edited_plan(
    plan: ActionPlan,
    edits: Mapping[str, str],
    *,
    previous_risk: RiskLevel,
    plan_version: int,
) -> tuple[ActionPlan, RiskLevel]:
    """Validate an edit patch into a new plan and re-grade risk upwards only."""
    action_id, params = _patch_plan(plan, edits)
    risk_level = grade_plan_risk(action_id, previous_risk, previous=previous_risk)
    try:
        new_plan = ActionPlan.model_validate(
            {
                "action_id": action_id,
                "params": params,
                "risk_level": risk_level,
                "dry_run_ok": plan.dry_run_ok,
                "status": "gated",
                "plan_version": plan_version,
            }
        )
    except ValidationError as exc:
        raise EditValidationError(str(exc)) from exc
    return new_plan, risk_level


def apply_edit(state: IncidentState) -> IncidentState:
    """Apply human edits to the plan, revalidate schema and re-grade risk upward only."""
    plan = state.get("plan")
    approval = state.get("approval")
    edits = approval.edits if approval is not None else None
    if plan is None or not edits:
        return _edit_rejected("plan or edits are missing")
    previous_risk = state.get("risk_level") or plan.risk_level
    new_version = state.get("plan_version", plan.plan_version) + 1
    try:
        new_plan, risk_level = build_edited_plan(
            plan,
            edits,
            previous_risk=previous_risk,
            plan_version=new_version,
        )
    except EditValidationError as exc:
        return _edit_rejected(str(exc))
    return {
        "plan": new_plan,
        "risk_level": risk_level,
        "plan_version": new_version,
        "approval": None,
        "status": "awaiting_approval",
    }


def _patch_plan(plan: ActionPlan, edits: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    action_id = plan.action_id
    params = dict(plan.params)
    for key, value in edits.items():
        if not isinstance(value, str):
            raise EditValidationError(f"edit value for {key!r} must be a string")
        if key == "action_id":
            if not _ACTION_ID_RE.match(value):
                raise EditValidationError(f"invalid action_id: {value!r}")
            action_id = value
        elif key.startswith(_PARAMS_PREFIX):
            name = key.removeprefix(_PARAMS_PREFIX)
            if not _PARAM_KEY_RE.match(name):
                raise EditValidationError(f"invalid param name: {name!r}")
            params[name] = value
        else:
            raise EditValidationError(f"unsupported edit key: {key!r}")
    return action_id, params


def _edit_rejected(message: str) -> IncidentState:
    return {
        "approval": None,
        "status": "awaiting_approval",
        "errors": [NodeError(node="apply_edit", kind="ERR_EDIT", message=message)],
    }


__all__ = [
    "EditValidationError",
    "GateRoute",
    "apply_edit",
    "build_edited_plan",
    "gate",
    "route_gate",
]
