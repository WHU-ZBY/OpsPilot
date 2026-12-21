"""Coordinator fan-out + per-source ReAct investigation subgraph (T04; design 09 §4.2)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Self, TypedDict, cast

import structlog
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send
from pydantic import BaseModel, Field, model_validator

from opspilot.auditor import default_auditor
from opspilot.models import AgentName, Evidence, SourceType, TriageResult
from opspilot.models.gateway import GatewayError, ModelGateway, Tier
from opspilot.settings import Settings, get_settings
from opspilot.state import IncidentState
from opspilot.tools.readonly import build_readonly_registry, default_readonly_sources
from opspilot.tools.registry import ToolRegistry
from opspilot.tools.spec import ToolSpec

logger = structlog.get_logger(__name__)

InvestigateSource = Literal["logs", "metrics"]
_DEFAULT_INCIDENT_ID = "incident"


@dataclass(frozen=True)
class _SourceProfile:
    tier: Tier
    source_types: tuple[SourceType, ...]
    degraded_names: tuple[str, ...]


@dataclass(frozen=True)
class _SourceTypeMeta:
    agent: AgentName
    degraded_name: str


# Settings exposes four fixed model tiers; metrics uses the standard-context flash tier.
_SOURCE_PROFILES: dict[InvestigateSource, _SourceProfile] = {
    "logs": _SourceProfile("logs", ("log",), ("logs",)),
    "metrics": _SourceProfile("triage", ("metric",), ("metrics",)),
}
_SOURCE_TYPE_META: dict[SourceType, _SourceTypeMeta] = {
    "log": _SourceTypeMeta("logs", "logs"),
    "metric": _SourceTypeMeta("metrics", "metrics"),
    "topology": _SourceTypeMeta("dispatcher", "topology"),
    "git": _SourceTypeMeta("dispatcher", "git"),
    "playbook": _SourceTypeMeta("dispatcher", "playbook"),
}
_OBSERVATION_SUMMARY_LIMIT = 512
_EVIDENCE_CONFIDENCE = 0.6


class ReActDecision(BaseModel):
    """Structured ReAct plan emitted by a source sub-agent."""

    thought: str = ""
    action: Literal["tool", "finish"] = "finish"
    tool: str | None = None
    args: dict[str, object] = Field(default_factory=dict)
    sufficient: bool = False

    @model_validator(mode="after")
    def _require_tool_for_tool_action(self) -> Self:
        if self.action == "tool" and not (self.tool or "").strip():
            raise ValueError("tool is required when action is 'tool'")
        return self


class Observation(TypedDict):
    """Single tool observation kept in the subgraph scratchpad only."""

    tool: str
    args: dict[str, object]
    ok: bool
    degraded: bool
    source_name: str
    summary: str


class InvestigateState(TypedDict, total=False):
    """Input/output contract + subgraph-only scratchpad (interface 03 §1.1)."""

    incident_id: str
    thread_id: str
    triage: TriageResult | None
    source: InvestigateSource
    query: str
    budget_tokens: int
    max_steps: int

    evidence: list[Evidence]
    degraded_sources: list[str]
    investigation_rounds: int
    token_spent: int

    scratchpad: list[Observation]
    step: int
    action: Literal["tool", "finish"]
    pending_tool: str | None
    pending_args: dict[str, object]
    sufficient: bool
    stale_steps: int
    last_observation: Observation | None


InvestigateGraph = StateGraph[InvestigateState, None, InvestigateState, InvestigateState]
InvestigateCompiledGraph = CompiledStateGraph[
    InvestigateState, None, InvestigateState, InvestigateState
]


@dataclass(frozen=True)
class InvestigationConfig:
    """Bounded-loop and baseline switches for investigation (FR-3)."""

    budget_tokens: int = 8000
    max_steps: int = 8
    timeout_s: float = 30.0
    single_agent: bool = False
    no_gain_limit: int = 2


class Investigator:
    """Coordinates Send fan-out and runs the bounded ReAct subgraph per source."""

    def __init__(
        self,
        gateway: ModelGateway,
        tools: ToolRegistry,
        config: InvestigationConfig | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._gateway = gateway
        self._tools = tools
        self._config = config if config is not None else InvestigationConfig()
        self._clock = clock if clock is not None else _utc_now
        self._subgraph = self._build_subgraph()

    def dispatch(self, state: IncidentState) -> list[Send]:
        """Fan out one investigation sub-agent per source (or a single baseline agent)."""
        incident_id = state.get("incident_id", _DEFAULT_INCIDENT_ID)
        triage = state.get("triage")
        base: dict[str, object] = {
            "incident_id": incident_id,
            "thread_id": state.get("thread_id", incident_id),
            "triage": triage,
            "query": _dispatch_query(incident_id, triage),
            "budget_tokens": self._config.budget_tokens,
            "max_steps": self._config.max_steps,
        }
        sources: tuple[InvestigateSource, ...] = (
            ("logs",) if self._config.single_agent else ("logs", "metrics")
        )
        return [Send("investigate", {**base, "source": source}) for source in sources]

    async def investigate(self, state: InvestigateState) -> InvestigateState:
        """Run the subgraph with timeout/exception isolation; return parent contract keys."""
        source = state.get("source", "logs")
        incident_id = state.get("incident_id", _DEFAULT_INCIDENT_ID)
        try:
            final = await asyncio.wait_for(
                self._subgraph.ainvoke(state),
                timeout=self._config.timeout_s,
            )
        except TimeoutError:
            logger.warning(
                "investigate_timeout",
                incident_id=incident_id,
                source=source,
                code="ERR_INVEST",
            )
            return self._degraded_output(source)
        except Exception as exc:
            logger.warning(
                "investigate_failed",
                incident_id=incident_id,
                source=source,
                code="ERR_INVEST",
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return self._degraded_output(source)
        final_state = cast(InvestigateState, final)
        return {
            "evidence": final_state.get("evidence", []),
            "degraded_sources": final_state.get("degraded_sources", []),
            "token_spent": final_state.get("token_spent", 0),
        }

    def _degraded_output(self, source: InvestigateSource) -> InvestigateState:
        return {
            "evidence": [],
            "degraded_sources": list(_degraded_names(source, self._config)),
            "token_spent": 0,
        }

    def _build_subgraph(self) -> InvestigateCompiledGraph:
        graph: InvestigateGraph = StateGraph(InvestigateState)
        graph.add_node("plan", self._plan)
        graph.add_node("act", self._act)
        graph.add_node("observe", self._observe)
        graph.add_edge(START, "plan")
        graph.add_conditional_edges(
            "plan",
            self._route_after_plan,
            {"act": "act", "finish": END},
        )
        graph.add_edge("act", "observe")
        graph.add_conditional_edges(
            "observe",
            self._route_after_observe,
            {"plan": "plan", "finish": END},
        )
        return graph.compile()

    async def _plan(self, state: InvestigateState) -> InvestigateState:
        source = state.get("source", "logs")
        token_spent = state.get("token_spent", 0)
        budget_tokens = state.get("budget_tokens", self._config.budget_tokens)
        step = state.get("step", 0)
        max_steps = state.get("max_steps", self._config.max_steps)
        if step >= max_steps or token_spent >= budget_tokens:
            return {
                "action": "finish",
                "pending_tool": None,
                "sufficient": False,
                "degraded_sources": _merge_degraded(
                    state.get("degraded_sources", []),
                    _degraded_names(source, self._config),
                ),
            }

        prompt = _build_plan_prompt(
            state=state,
            source=source,
            specs=self._specs_for_source(source),
            budget_tokens=budget_tokens,
            max_steps=max_steps,
            token_spent=token_spent,
            step=step,
        )
        trace_id = _trace_id(state.get("incident_id", _DEFAULT_INCIDENT_ID))
        try:
            result = await self._gateway.structured_call(
                prompt,
                ReActDecision,
                tier=_SOURCE_PROFILES[source].tier,
                trace_id=trace_id,
            )
        except GatewayError as exc:
            logger.warning(
                "investigate_model_failed",
                incident_id=state.get("incident_id"),
                source=source,
                code=exc.code,
                error=str(exc),
            )
            return {
                "token_spent": token_spent + exc.tokens,
                "action": "finish",
                "pending_tool": None,
                "degraded_sources": _merge_degraded(
                    state.get("degraded_sources", []),
                    _degraded_names(source, self._config),
                ),
            }
        decision = result.value
        new_token_spent = token_spent + result.tokens
        updates: InvestigateState = {
            "token_spent": new_token_spent,
            "action": decision.action,
            "pending_tool": decision.tool,
            "pending_args": dict(decision.args),
            "sufficient": decision.sufficient,
        }
        if decision.action == "tool" and new_token_spent >= budget_tokens:
            updates["degraded_sources"] = _merge_degraded(
                state.get("degraded_sources", []),
                _degraded_names(source, self._config),
            )
        return updates

    async def _act(self, state: InvestigateState) -> InvestigateState:
        source = state.get("source", "logs")
        incident_id = state.get("incident_id", _DEFAULT_INCIDENT_ID)
        step = state.get("step", 0) + 1
        tool = state.get("pending_tool") or ""
        args = dict(state.get("pending_args", {}))
        allowed = {spec.name for spec in self._specs_for_source(source)}
        if tool not in allowed:
            observation: Observation = {
                "tool": tool,
                "args": args,
                "ok": False,
                "degraded": False,
                "source_name": _degraded_names(source, self._config)[0],
                "summary": (
                    f"policy rejected: tool {tool!r} is not allowed for source {source!r}"
                ),
            }
            return {"last_observation": observation, "step": step}

        result = await self._tools.invoke(
            tool,
            args,
            call_id=f"c-{incident_id}-{source}-{step}",
            trace_id=_trace_id(incident_id),
        )
        if result.error is not None:
            summary = result.error.message
        else:
            summary = json.dumps(result.result, ensure_ascii=False, default=str)
        source_type = self._tools.source_of(tool)
        observation = {
            "tool": tool,
            "args": args,
            "ok": result.ok,
            "degraded": result.degraded,
            "source_name": _SOURCE_TYPE_META[source_type].degraded_name,
            "summary": summary[:_OBSERVATION_SUMMARY_LIMIT],
        }
        return {"last_observation": observation, "step": step}

    def _observe(self, state: InvestigateState) -> InvestigateState:
        observation = state.get("last_observation")
        if observation is None:
            return {}
        source = state.get("source", "logs")
        incident_id = state.get("incident_id", _DEFAULT_INCIDENT_ID)
        scratchpad = [*state.get("scratchpad", []), observation]
        evidence = list(state.get("evidence", []))
        degraded = list(state.get("degraded_sources", []))
        stale_steps = state.get("stale_steps", 0)
        if observation["ok"]:
            candidate = self._evidence_from_observation(incident_id, observation)
            if any(item.evidence_id == candidate.evidence_id for item in evidence):
                stale_steps += 1
            else:
                evidence.append(candidate)
                stale_steps = 0
        elif observation["degraded"]:
            degraded = _merge_degraded(degraded, (observation["source_name"],))
        else:
            stale_steps += 1
        if _gates_exhausted(state, self._config):
            degraded = _merge_degraded(degraded, _degraded_names(source, self._config))
        return {
            "scratchpad": scratchpad,
            "evidence": evidence,
            "degraded_sources": degraded,
            "stale_steps": stale_steps,
        }

    def _evidence_from_observation(
        self,
        incident_id: str,
        observation: Observation,
    ) -> Evidence:
        source_type = self._tools.source_of(observation["tool"])
        source_ref = f"{observation['tool']}://{_canonical_json(observation['args'])}"
        snippet = observation["summary"][:_OBSERVATION_SUMMARY_LIMIT]
        return Evidence(
            evidence_id=_evidence_id(incident_id, source_type, source_ref, snippet),
            source_type=source_type,
            source_ref=source_ref,
            snippet=snippet,
            ts=self._clock(),
            confidence=_EVIDENCE_CONFIDENCE,
            agent=_SOURCE_TYPE_META[source_type].agent,
        )

    def _specs_for_source(self, source: InvestigateSource) -> list[ToolSpec]:
        source_types: tuple[SourceType, ...]
        if self._config.single_agent:
            source_types = ("log", "metric")
        else:
            source_types = _SOURCE_PROFILES[source].source_types
        return [
            spec
            for source_type in source_types
            for spec in self._tools.tool_specs(source=source_type)
        ]

    def _route_after_plan(self, state: InvestigateState) -> Literal["act", "finish"]:
        if state.get("degraded_sources"):
            return "finish"
        if state.get("action", "finish") != "tool" or state.get("sufficient", False):
            return "finish"
        if _gates_exhausted(state, self._config):
            return "finish"
        return "act"

    def _route_after_observe(self, state: InvestigateState) -> Literal["plan", "finish"]:
        if state.get("degraded_sources"):
            return "finish"
        if _gates_exhausted(state, self._config):
            return "finish"
        if state.get("stale_steps", 0) >= self._config.no_gain_limit:
            return "finish"
        return "plan"


def default_investigator(settings: Settings | None = None) -> Investigator:
    """Build the production investigator (model gateway + readonly tool registry)."""
    cfg = settings if settings is not None else get_settings()
    config = InvestigationConfig(
        budget_tokens=cfg.investigation_budget_tokens,
        max_steps=cfg.investigation_max_steps,
        timeout_s=cfg.investigation_timeout_s,
        single_agent=cfg.investigation_single_agent,
        no_gain_limit=cfg.investigation_no_gain_limit,
    )
    return Investigator(
        gateway=ModelGateway(cfg),
        tools=build_readonly_registry(
            default_readonly_sources(cfg), audit=default_auditor(cfg)
        ),
        config=config,
    )


def dispatcher_node(state: IncidentState) -> IncidentState:
    """Coordinator trigger node; counts one investigation round per fan-out."""
    del state
    return {"investigation_rounds": 1}


def _build_plan_prompt(
    *,
    state: InvestigateState,
    source: InvestigateSource,
    specs: Sequence[ToolSpec],
    budget_tokens: int,
    max_steps: int,
    token_spent: int,
    step: int,
) -> str:
    tools_payload = [
        {
            "name": spec.name,
            "description": spec.description,
            "args_schema": spec.args_schema,
        }
        for spec in specs
    ]
    scratchpad = [
        {
            "tool": observation["tool"],
            "ok": observation["ok"],
            "degraded": observation["degraded"],
            "summary": observation["summary"],
        }
        for observation in state.get("scratchpad", [])
    ]
    triage = state.get("triage")
    triage_text = triage.model_dump_json() if triage is not None else "null"
    return (
        "你是 OpsPilot 的只读调查子 Agent. 依据历史观察决定下一步: 调用一个可用工具或结束调查.\n"
        f"事故 ID: {state.get('incident_id', '')}\n"
        f"调查源: {source}\n"
        f"子问题: {state.get('query', '')}\n"
        f"降噪结果: {triage_text}\n"
        f"步数: {step}/{max_steps}\n"
        f"Token: {token_spent}/{budget_tokens}\n"
        f"可用工具(仅可调用以下工具):\n{json.dumps(tools_payload, ensure_ascii=False)}\n"
        f"历史观察:\n{json.dumps(scratchpad, ensure_ascii=False)}\n"
        "仅输出 ReActDecision JSON: action='tool' 时提供 tool 与 args; "
        "无需继续时 action='finish' 且 sufficient=true."
    )


def _dispatch_query(incident_id: str, triage: TriageResult | None) -> str:
    if triage is not None and triage.rationale:
        return f"调查事故 {incident_id} 的根因: {triage.rationale}"
    return f"调查事故 {incident_id} 的根因"


def _gates_exhausted(state: InvestigateState, config: InvestigationConfig) -> bool:
    step = state.get("step", 0)
    max_steps = state.get("max_steps", config.max_steps)
    token_spent = state.get("token_spent", 0)
    budget_tokens = state.get("budget_tokens", config.budget_tokens)
    return step >= max_steps or token_spent >= budget_tokens


def _degraded_names(
    source: InvestigateSource,
    config: InvestigationConfig,
) -> tuple[str, ...]:
    if config.single_agent:
        return ("logs", "metrics")
    return _SOURCE_PROFILES[source].degraded_names


def _merge_degraded(existing: Sequence[str], names: Sequence[str]) -> list[str]:
    merged = list(existing)
    for name in names:
        if name not in merged:
            merged.append(name)
    return merged


def _canonical_json(args: dict[str, object]) -> str:
    return json.dumps(args, ensure_ascii=False, sort_keys=True)


def _evidence_id(
    incident_id: str,
    source_type: str,
    source_ref: str,
    snippet: str,
) -> str:
    digest = hashlib.sha1(
        f"{incident_id}|{source_type}|{source_ref}|{snippet}".encode()
    ).hexdigest()
    return f"ev-{digest[:12]}"


def _trace_id(incident_id: str) -> str:
    return f"trace-{incident_id}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "InvestigateCompiledGraph",
    "InvestigateGraph",
    "InvestigateSource",
    "InvestigateState",
    "InvestigationConfig",
    "Investigator",
    "Observation",
    "ReActDecision",
    "default_investigator",
    "dispatcher_node",
]
