"""Deterministic model/tool/executor seams for offline demos and evaluation (FR-12 --mock)."""

from __future__ import annotations

import asyncio
import json
import re
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from opspilot.agents.diagnose import Diagnoser
from opspilot.agents.investigate import InvestigationConfig, Investigator
from opspilot.agents.plan import Planner
from opspilot.auditor import Auditor, InMemoryAuditSink
from opspilot.executor import (
    AuditSink,
    Executor,
    InMemoryExecutionStore,
    SandboxLimits,
    ServiceState,
    SimulatedCluster,
    SimulatedSandbox,
)
from opspilot.finalize import Finalizer
from opspilot.graph import SpineCompiledGraph, compile_graph
from opspilot.memory import MemoryService
from opspilot.models.gateway import ChatFn, ModelGateway, RawCompletion
from opspilot.rag.embedder import HashingEmbedder
from opspilot.rag.fusion import LexicalReranker
from opspilot.rag.retriever import RetrievalConfig, Retriever
from opspilot.rag.schemas import Chunk, Principal, RetrievalFilters
from opspilot.rag.store import InMemoryChunkStore, RagStore
from opspilot.settings import Settings
from opspilot.storage.audit import InMemoryAuditStore
from opspilot.storage.memory import InMemoryMemoryStore
from opspilot.tools.readonly import (
    InMemoryTopology,
    ReadonlySources,
    StaticGitHistory,
    build_readonly_registry,
)
from opspilot.tools.spec import ToolExecutionError

LOKI_QUERY_ARGS: dict[str, object] = {
    "query": '{app="svc-a"} |= "error"',
    "start": "2026-12-13T07:55:00Z",
    "end": "2026-12-13T08:05:00Z",
}
PROM_QUERY_ARGS: dict[str, object] = {
    "query": "container_memory_usage_bytes",
    "start": "2026-12-13T07:55:00Z",
    "end": "2026-12-13T08:05:00Z",
}


def completion(
    *,
    content: str | None = None,
    tool_arguments: str | None = None,
    model: str = "m",
    tokens: int = 10,
) -> RawCompletion:
    return RawCompletion(
        content=content,
        tool_arguments=tool_arguments,
        model=model,
        tokens=tokens,
    )


def decision_completion(
    action: str = "finish",
    *,
    tool: str | None = None,
    args: Mapping[str, object] | None = None,
    sufficient: bool = False,
    model: str = "m",
    tokens: int = 10,
) -> RawCompletion:
    payload: dict[str, object] = {
        "thought": "",
        "action": action,
        "tool": tool,
        "args": dict(args or {}),
        "sufficient": sufficient,
    }
    return completion(content=json.dumps(payload), model=model, tokens=tokens)


def diagnose_completion(
    hypotheses: Sequence[Mapping[str, object]],
    *,
    root_cause_index: int = 0,
    need_more: bool = False,
    model: str = "m-diagnose",
    tokens: int = 10,
) -> RawCompletion:
    payload: dict[str, object] = {
        "hypotheses": [dict(item) for item in hypotheses],
        "root_cause_index": root_cause_index,
        "need_more": need_more,
    }
    return completion(content=json.dumps(payload), model=model, tokens=tokens)


def plan_completion(
    action_id: str = "restart_service",
    *,
    params: Mapping[str, str] | None = None,
    risk_level: str = "L0",
    dry_run_ok: bool = True,
    citations: Sequence[str] | None = None,
    model: str = "m-plan",
    tokens: int = 10,
) -> RawCompletion:
    payload: dict[str, object] = {
        "action_id": action_id,
        "params": dict(params if params is not None else {"service": "svc-a"}),
        "risk_level": risk_level,
        "dry_run_ok": dry_run_ok,
        "citations": list(citations or []),
    }
    return completion(content=json.dumps(payload), model=model, tokens=tokens)


def prompt_evidence_ids(kwargs: dict[str, Any]) -> list[str]:
    prompt = str(kwargs.get("messages", [{}])[0].get("content", ""))
    matches = re.findall(r'"evidence_id":\s*"([^"]+)"', prompt)
    return list(dict.fromkeys(matches))


def diagnosis_from_prompt(
    *,
    confidence: float = 0.9,
    need_more: bool = False,
    statement: str = "memory leak in svc-a",
    tokens: int = 10,
) -> Callable[[dict[str, Any]], RawCompletion]:
    def respond(kwargs: dict[str, Any]) -> RawCompletion:
        evidence_ids = prompt_evidence_ids(kwargs)
        return diagnose_completion(
            [
                {
                    "statement": statement,
                    "confidence": confidence,
                    "evidence_ids": evidence_ids,
                }
            ],
            need_more=need_more,
            model="m-diagnose",
            tokens=tokens,
        )

    return respond


ScriptItem = RawCompletion | BaseException | Callable[[dict[str, Any]], RawCompletion]


class DeterministicChat:
    """Parallel-safe scripted ChatFn (replays per-model queues or callables)."""

    def __init__(self, scripts: Mapping[str, Sequence[ScriptItem]]) -> None:
        self._queues: dict[str, deque[ScriptItem]] = {
            model: deque(items) for model, items in scripts.items()
        }
        self._lock = asyncio.Lock()
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> RawCompletion:
        model = str(kwargs["model"])
        async with self._lock:
            self.calls.append(kwargs)
            queue = self._queues.get(model)
            if not queue:
                raise AssertionError(f"DeterministicChat has no responses for {model}")
            item = queue.popleft()
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, RawCompletion):
            return item
        return item(kwargs)

    def extend(self, model: str, items: Sequence[ScriptItem]) -> None:
        queue = self._queues.setdefault(model, deque())
        queue.extend(items)


def mock_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "opencode_api_key": "mock-key",
        "opencode_base_url": "https://mock.local/v1",
        "model_triage": "m-triage",
        "model_logs": "m-logs",
        "model_diagnose": "m-diagnose",
        "model_plan": "m-plan",
        "model_fallback": "m-fallback",
        "model_timeout_s": 5.0,
        "model_max_retries": 0,
        "model_retry_base_delay_s": 0.0,
    }
    defaults.update(overrides)
    return Settings(**defaults)


async def _no_sleep(_: float) -> None:
    return None


def make_gateway(
    chat: ChatFn,
    *,
    spans: list[Any] | None = None,
    settings: Settings | None = None,
) -> ModelGateway:
    return ModelGateway(
        settings if settings is not None else mock_settings(),
        chat_fn=chat,
        sleep=_no_sleep,
        on_span=spans.append if spans is not None else None,
    )


def make_diagnoser(chat: ChatFn) -> Diagnoser:
    from opspilot.agents.diagnose import DiagnoseConfig

    return Diagnoser(make_gateway(chat), DiagnoseConfig())


def seeded_rag_store(
    content: str = "svc-a memory leak restart deployment steps",
    *,
    chunk_id: str = "pb-1-c1",
    playbook_id: str = "pb-1",
    service: str = "svc-a",
    permission_scope: Sequence[str] = ("oncall",),
) -> InMemoryChunkStore:
    store = InMemoryChunkStore()
    store.seed(
        [
            Chunk(
                chunk_id=chunk_id,
                playbook_id=playbook_id,
                chunk_index=0,
                chunk_role="child",
                content=content,
                heading_path="Runbook/Remediation",
                tenant="default",
                service=service,
                version="1",
                status="published",
                permission_scope=list(permission_scope),
            )
        ]
    )
    return store


def make_retriever(
    store: RagStore | None = None,
    *,
    sufficiency_min_coverage: float = 1.0,
) -> Retriever:
    return Retriever(
        store if store is not None else seeded_rag_store(),
        HashingEmbedder(),
        reranker=LexicalReranker(),
        config=RetrievalConfig(
            candidate_k=5,
            rrf_k=60,
            sufficiency_min_coverage=sufficiency_min_coverage,
        ),
    )


def make_planner(
    chat: ChatFn,
    *,
    store: RagStore | None = None,
    allowed_services: Sequence[str] = ("svc-a", "svc-b"),
    principal: Principal | None = None,
) -> Planner:
    principal_obj = (
        principal
        if principal is not None
        else Principal(
            user_id="u-mock",
            roles=["oncall"],
            allowed_services=list(allowed_services),
            tenant="default",
        )
    )
    filters = RetrievalFilters(
        tenant=principal_obj.tenant,
        limit=3,
        rerank=False,
        parent_expand=False,
    )
    return Planner(make_gateway(chat), make_retriever(store), principal_obj, filters)


class FakeLogsSource:
    def __init__(
        self,
        *,
        fail: bool = False,
        payload: Mapping[str, object] | None = None,
    ) -> None:
        self.fail = fail
        self.payload = (
            dict(payload)
            if payload is not None
            else {
                "streams": [
                    {
                        "stream": {"app": "svc-a"},
                        "values": [["2026-12-13T08:00:00Z", "OutOfMemoryError"]],
                    }
                ]
            }
        )
        self.calls: list[dict[str, object]] = []

    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        limit: int = 100,
    ) -> dict[str, object]:
        self.calls.append({"query": query, "start": start, "end": end, "limit": limit})
        if self.fail:
            raise ToolExecutionError("loki unavailable")
        return dict(self.payload)


class FakeMetricsSource:
    def __init__(
        self,
        *,
        fail: bool = False,
        payload: Mapping[str, object] | None = None,
    ) -> None:
        self.fail = fail
        self.payload = (
            dict(payload)
            if payload is not None
            else {
                "series": [
                    {
                        "metric": {
                            "__name__": "container_memory_usage_bytes",
                            "service": "svc-a",
                        },
                        "values": [[1734076800, "734003200"]],
                    }
                ]
            }
        )
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def _respond(self, method: str, args: dict[str, object]) -> dict[str, object]:
        self.calls.append((method, args))
        if self.fail:
            raise ToolExecutionError("prometheus unavailable")
        return dict(self.payload)

    async def query_range(
        self, query: str, start: str, end: str, step: str = "60s"
    ) -> dict[str, object]:
        return await self._respond(
            "query_range", {"query": query, "start": start, "end": end, "step": step}
        )

    async def query(self, query: str) -> dict[str, object]:
        return await self._respond("query", {"query": query})

    async def labels(self) -> dict[str, object]:
        return await self._respond("labels", {})

    async def series(self, match: str) -> dict[str, object]:
        return await self._respond("series", {"match": match})


def make_executor(
    *,
    services: Mapping[str, ServiceState] | None = None,
    fail_actions: Sequence[str] = (),
    allowed_services: Sequence[str] = ("svc-a", "svc-b"),
    allowed_namespaces: Sequence[str] = ("prod",),
    max_replicas: int = 10,
    audit: AuditSink | None = None,
) -> Executor:
    cluster_services = (
        dict(services)
        if services is not None
        else {name: ServiceState() for name in allowed_services}
    )
    cluster = SimulatedCluster(cluster_services, fail_actions=fail_actions)
    sandbox = SimulatedSandbox(
        cluster,
        limits=SandboxLimits(
            timeout_s=5.0,
            max_replicas=max_replicas,
            egress_allowlist=tuple(allowed_services),
        ),
    )
    return Executor(
        InMemoryExecutionStore(),
        sandbox,
        allowed_services=list(allowed_services),
        allowed_namespaces=list(allowed_namespaces),
        max_replicas=max_replicas,
        audit=audit if audit is not None else InMemoryAuditSink(),
    )


def make_finalizer() -> Finalizer:
    auditor = Auditor(InMemoryAuditStore())
    memory = MemoryService(InMemoryMemoryStore(), auditor=auditor)
    return Finalizer(memory=memory, auditor=auditor)


def default_mock_script() -> DeterministicChat:
    return DeterministicChat(
        {
            "m-logs": [
                decision_completion(
                    "tool",
                    tool="loki_query_range",
                    args=LOKI_QUERY_ARGS,
                    model="m-logs",
                ),
                decision_completion("finish", sufficient=True, model="m-logs"),
            ],
            "m-triage": [
                decision_completion(
                    "tool",
                    tool="prom_query_range",
                    args=PROM_QUERY_ARGS,
                    model="m-triage",
                ),
                decision_completion("finish", sufficient=True, model="m-triage"),
            ],
            "m-diagnose": [diagnosis_from_prompt(confidence=0.9)],
            "m-plan": [
                plan_completion(
                    action_id="restart_service",
                    params={"service": "svc-a"},
                    risk_level="L0",
                    model="m-plan",
                )
            ],
        }
    )


def repeat_script(script: DeterministicChat, times: int) -> DeterministicChat:
    if times <= 1:
        return script
    extended = DeterministicChat({})
    for model, queue in script._queues.items():
        base = list(queue)
        extended._queues[model] = deque(base * times)
    return extended


@dataclass(frozen=True)
class MockRuntime:
    graph: SpineCompiledGraph
    script: DeterministicChat
    logs: FakeLogsSource
    metrics: FakeMetricsSource
    executor: Executor
    finalizer: Finalizer
    audit: InMemoryAuditSink


def build_mock_graph(
    script: DeterministicChat | None = None,
    *,
    logs: FakeLogsSource | None = None,
    metrics: FakeMetricsSource | None = None,
    rag_store: RagStore | None = None,
    services: Mapping[str, ServiceState] | None = None,
    allowed_services: Sequence[str] = ("svc-a", "svc-b"),
    allowed_namespaces: Sequence[str] = ("prod",),
    fail_actions: Sequence[str] = (),
    topology_dependencies: Mapping[str, Sequence[str]] | None = None,
) -> MockRuntime:
    resolved_script = script if script is not None else default_mock_script()
    logs_source = logs if logs is not None else FakeLogsSource()
    metrics_source = metrics if metrics is not None else FakeMetricsSource()
    registry = build_readonly_registry(
        ReadonlySources(
            metrics=metrics_source,
            logs=logs_source,
            topology=InMemoryTopology(
                dict(topology_dependencies)
                if topology_dependencies is not None
                else {name: ["db"] for name in allowed_services}
            ),
            git=StaticGitHistory(),
        )
    )
    investigator = Investigator(
        make_gateway(resolved_script),
        registry,
        InvestigationConfig(timeout_s=5.0),
    )
    diagnoser = make_diagnoser(resolved_script)
    planner = make_planner(
        resolved_script,
        store=rag_store,
        allowed_services=allowed_services,
    )
    audit_sink = InMemoryAuditSink()
    executor = make_executor(
        services=services,
        fail_actions=fail_actions,
        allowed_services=allowed_services,
        allowed_namespaces=allowed_namespaces,
        audit=audit_sink,
    )
    finalizer = make_finalizer()
    graph = compile_graph(
        investigator=investigator,
        diagnoser=diagnoser,
        planner=planner,
        executor=executor,
        finalizer=finalizer,
    )
    return MockRuntime(
        graph=graph,
        script=resolved_script,
        logs=logs_source,
        metrics=metrics_source,
        executor=executor,
        finalizer=finalizer,
        audit=audit_sink,
    )


__all__ = [
    "LOKI_QUERY_ARGS",
    "PROM_QUERY_ARGS",
    "DeterministicChat",
    "FakeLogsSource",
    "FakeMetricsSource",
    "MockRuntime",
    "build_mock_graph",
    "completion",
    "decision_completion",
    "default_mock_script",
    "diagnose_completion",
    "diagnosis_from_prompt",
    "make_diagnoser",
    "make_executor",
    "make_finalizer",
    "make_gateway",
    "make_planner",
    "make_retriever",
    "mock_settings",
    "plan_completion",
    "prompt_evidence_ids",
    "repeat_script",
    "seeded_rag_store",
]
