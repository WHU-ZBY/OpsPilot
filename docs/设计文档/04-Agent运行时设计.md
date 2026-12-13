---
title: OpsPilot Agent 运行时设计（State + Graph）
version: v0.1
status: 草案（待评审）
date: 2026-12-13
tags:
  - opspilot/runtime
  - opspilot/state
  - opspilot/graph
  - langgraph
  - project/aiops
---

# OpsPilot Agent 运行时设计（State + Graph）

> [!abstract] 边界
> 本文合并 **State（共享内存 / 数据契约）** 与 **Graph（控制流 / 运行时）**：字段与 reducer、序列化边界、子图契约、节点/路由/循环/HITL/降级、图构建骨架。
> 各 Agent 内部逻辑见《09-Agent 层》；检索算法见《10-RAG》；审批分级见《11-HITL》；失败定位/安全见《12》；表结构见《06》。

> [!note] 本文件由原《04-State 设计》《05-Agent 流程与 Graph》合并（2026-12-13）。机制细节已分流到 09/10/12，本文只保留运行时相关。

---

# 第一部分 State（数据契约）

## A.1 边界与原则

- State 是 LangGraph 的**共享内存**，也是 checkpoint 的**序列化对象**；必须**可 JSON 序列化**且**足够小**（否则恢复慢、interrupt 变重）。
- 原则：**瘦身**（控制状态 + 摘要 + 指针，原文外置）/ **reducer 驱动**（并行字段必声明 reducer）/ **可序列化** / **纯数据** / **显式演进**（`state_version`）。

## A.2 State 总览（TypedDict + Annotated reducer）

```python
from __future__ import annotations
import operator
from datetime import datetime
from typing import Annotated, Literal, TypedDict
from opspilot.models import (
    ActionPlan, ApprovalDecision, ContextState, Evidence, ExecutionResult,
    Hypothesis, NodeError, TriageResult, VerificationResult,
)

def merge_evidence(left: list[Evidence], right: list[Evidence]) -> list[Evidence]:
    """并行子 Agent 合并证据：按 evidence_id 去重、按 ts 排序、按上限裁剪。"""
    by_id: dict[str, Evidence] = {e.evidence_id: e for e in left}
    for e in right:
        by_id.setdefault(e.evidence_id, e)
    merged = sorted(by_id.values(), key=lambda e: e.ts)
    cap = 200
    if len(merged) > cap:
        merged = sorted(merged, key=lambda e: (e.confidence, e.ts), reverse=True)[:cap]
    return merged

def merge_sources(left: list[str], right: list[str]) -> list[str]:
    return sorted(set(left) | set(right))

class IncidentState(TypedDict, total=False):
    incident_id: str
    thread_id: str
    alert_ids: list[str]
    state_version: int
    triage: TriageResult | None
    # 调查（并行写入，必须有 reducer）
    evidence: Annotated[list[Evidence], merge_evidence]
    investigation_rounds: Annotated[int, operator.add]
    token_spent: Annotated[int, operator.add]
    degraded_sources: Annotated[list[str], merge_sources]
    # 诊断（单写）
    hypotheses: list[Hypothesis]
    root_cause: Hypothesis | None
    confidence: float
    plan_version: int
    # 上下文 / 记忆（compact / finalize 写）
    context: ContextState | None
    memory_refs: list[str]
    # 方案 / 审批 / 执行 / 验证（单写）
    plan: ActionPlan | None
    risk_level: Literal["L0", "L1", "L2"] | None
    approval: ApprovalDecision | None
    execution: ExecutionResult | None
    verification: VerificationResult | None
    # 控制
    status: Literal["triage", "investigating", "diagnosed", "awaiting_approval",
                    "executing", "verifying", "done", "escalated", "failed"]
    errors: Annotated[list[NodeError], operator.add]
    audit_ref: str | None
```

## A.3 字段职责表

| 字段 | reducer | 写者 | 读者 | 序列化注意 |
| --- | --- | --- | --- | --- |
| `incident_id` / `thread_id` | 无（单写） | ingest | 全部 | — |
| `triage` | 无 | triage | dispatcher | 摘要级 |
| `evidence` | **merge_evidence** | 子图 | diagnose/plan | 摘要+指针，非原文 |
| `investigation_rounds` / `token_spent` | **operator.add** | 子图/diagnose | 路由/预算 | — |
| `degraded_sources` | **merge_sources** | 子图 | diagnose/route | — |
| `root_cause` / `confidence` | 无（单写） | diagnose | plan | — |
| `plan_version` | 无（单写） | diagnose/plan | 路由/审计 | 单调递增 |
| `context` | 无（单写） | compact | 各 LLM 节点 | 摘要+保留项，原文外置 |
| `memory_refs` | 无 | finalize | plan | 指针，非正文 |
| `plan` / `risk_level` | 无 | plan | gate | 参数结构化 |
| `execution` / `verification` | 无 | execute/verify | verify/finalize | 结果摘要 |
| `status` | 无（单写） | 各节点 | 路由 | — |
| `errors` | **operator.add** | 任意节点 | finalize | 截断 |

## A.4 reducer 详解

- **并行必须用 reducer**：logs/metrics 同超步并行都写 `evidence`；无 reducer 会抛 `InvalidUpdateError`，有则合并避免 lost update。
- **`merge_evidence` 三件事**：去重（`evidence_id`）/ 排序（`ts`）/ 上限 cap 200（按 confidence+ts 保留高分近因，防 state 膨胀）。
- **累加**：`investigation_rounds`/`token_spent` 用 `operator.add`。
- **集合**：`degraded_sources` 用并集。
- **覆盖型**：`plan`/`root_cause`/`status` 单写覆盖，须保证同超步只一个节点写。

## A.5 Evidence 与 ContextState

```python
class Evidence(BaseModel):
    evidence_id: str                       # <source_type>-<hash>
    source_type: Literal["log", "metric", "topology", "git", "playbook"]
    source_ref: str
    snippet: str = Field(max_length=512)   # 摘要，非原文
    ts: datetime
    confidence: float = Field(ge=0, le=1)
    agent: Literal["logs", "metrics", "dispatcher"]
    payload_ref: str | None = None         # 原文指针

class ContextState(BaseModel):
    token_budget: int
    retained: dict[str, str]               # 目标/约束/否定条件/未完成项
    summary: str                           # 过程摘要（有损）
    evidence_ids: list[str]
    payload_refs: list[str]
    compaction_count: int
```

> [!important] grounding
> `diagnose`/`plan` 引用的 `evidence_id` 必须在本 incident 的 `evidence` 集合中真实存在，否则拒绝（防幻觉）。压缩由 `compact` 节点写 `context`，原文不内联。

## A.6 序列化边界

| 能进 State | 不能进 State |
| --- | --- |
| Pydantic（json 可序列化）/ TypedDict / 基础类型 / enum / datetime | DB 连接、httpx/LLM client、不可 JSON 化对象、大段原文 |

- Pydantic 统一 `model_dump(mode="json")`；**能派生就不存**（如 `idempotency_key`）。

## A.7 checkpoint 瘦身

- 单 Evidence ≈ 300B，cap 200 → ≈60KB；单 checkpoint 控在百 KB 内。
- 反模式：顶层堆全量 messages、evidence 塞日志原文 → checkpoint 到 MB 级。
- 子 Agent 对话 scratchpad 留**子图局部**；监控 checkpoint 大小/写入延迟。

## A.8 子图 State 契约（父↔子）

- 子图有精简 State（`query`/`budget`/`evidence_out`）。
- 父 `dispatcher` 构造子图输入（`incident_id`/`query`/`budget`），子图回传 `Evidence` 经 `merge_evidence` 合并。
- 同名字段共享，异名显式映射；子图独立单测/回放/限流。

## A.9 幂等 / schema 演进 / 不变量

- `execute.attempt` 来自**确定性 state**，调用副作用**前**固定；`idempotency_key=incident_id+action_id+attempt` 派生不存；禁止节点内自增 attempt。
- 演进：加字段给默认（`total=False`）；不轻删；`state_version` + 迁移函数。
- 不变量：`awaiting_approval ⇒ plan+risk_level`；`diagnosed ⇒ root_cause 且引用存在`；违反→degraded+转人工。

---

# 第二部分 Graph（控制流 / 运行时）

## B.1 边界与原则

- 只管**流程编排**：节点、路由、循环、中断、降级。字段见 Part A；工具签名见《接口文档·MCP》；表见《06》。
- 原则：**纯函数节点** / **显式路由**（conditional edges）/ **有界循环**（轮次+预算）/ **子图隔离** / **中断即持久化**。

## B.2 顶层节点清单

| 节点 | 职责 | 读 | 写 | 出口 |
| --- | --- | --- | --- | --- |
| `ingest` | 幂等去重、落 alert | 告警输入 | `incident_id`/`alert_ids` | → triage |
| `triage` | 规则降噪 + LLM 研判，聚合 | alert_ids | `triage`/`status` | 噪声→END；否则→dispatcher |
| `dispatcher` | Coordinator：调度子 Agent | triage/evidence/rounds | （派发） | → 子图 |
| `investigate` | 子图：logs/metrics 取证 | query/budget/contract | `evidence`/`degraded_sources` | → compact |
| `compact` | 上下文压缩 | 全量上下文/token_spent | `context` | → diagnose |
| `diagnose` | 融合/排序/置信度；重规划 | evidence/plan_version | `root_cause`/`confidence`/`rounds`/`plan_version` | 不足→dispatcher；足→plan |
| `plan` | 混合检索 + 方案生成 + 分级 | root_cause/evidence | `plan`/`risk_level` | → gate |
| `gate` | HITL 审批（interrupt） | plan/risk_level | `approval`/`status` | L0→execute；人审→execute/reject |
| `execute` | 幂等执行（白名单+dry-run） | approval/plan | `execution` | → verify |
| `verify` | 验证恢复，失败回滚 | execution | `verification`/`status` | 恢复→finalize；失败→rollback/escalate |
| `finalize` | 复盘、分层记忆、审计 | 全部 | `status`/`audit_ref` | → END |

## B.3 图拓扑（含 compact）

```text
START → [ingest] ─(噪声)→ END(dropped)
                 └→ [triage] → [dispatcher] ─fan-out(Send)─┬→ [investigate:logs]  ┐
                                                             └→ [investigate:metrics] ┤
                                            ▼ (merge_evidence reducer)                │
                                       [compact] → [diagnose]                         │
                          (confidence<阈值 且 rounds<3 且 预算足) ──► 回 [dispatcher]
                                            ▼ (足够/预算尽)
                                         [plan] → [gate] ─L0────────────► [execute]
                                                   └ interrupt(L1/L2) → 审批台
                                                          └─ approve→ [execute] / reject→ [finalize]
                                            [execute] → [verify] ─(未恢复) rollback─► escalate
                                                          └─(恢复)→ [finalize] → END
```

## B.4 条件路由

| 决策点 | 条件 | 去向 |
| --- | --- | --- |
| triage | 噪声/静默/重复 | END（dropped，审计） |
| diagnose | `confidence≥阈值` 或预算尽或 `rounds≥3` | plan |
| diagnose | 证据不足且 rounds<3 且预算足 | 回 dispatcher |
| gate | L0 | execute（自动） |
| gate | L1/L2 + approve/edit | execute（edit 先重校验） |
| gate | reject | finalize(rejected) |
| verify | 恢复 / 未恢复 | finalize / 回滚→escalate |

> 预算/轮次耗尽或不收敛 → `escalated`，转人工并附证据。

## B.5 调查子图（Coordinator + 并行 fan-out）

- `dispatcher` 用 `Send` 并行派发 logs/metrics 子图（map-reduce）；子图内各自小 ReAct 循环。
- 结果经 `merge_evidence` 合并回父 State（A.4）；字段映射见 A.8。

```python
from langgraph.types import Send
def dispatch(state: IncidentState) -> list[Send]:
    base = {"incident_id": state["incident_id"], "triage": state["triage"]}
    return [Send("investigate", {**base, "source": s, "budget": 8000})
            for s in ("logs", "metrics")]
```

## B.6 有界调查循环

三闸任一触发即收敛：`rounds≥3` / `token_spent≥预算` / `confidence≥阈值`。

```python
def route_after_diagnose(state: IncidentState) -> str:
    if state["confidence"] >= 0.7: return "plan"
    if state["investigation_rounds"] >= 3 or state["token_spent"] >= 60_000:
        return "escalate"
    return "dispatcher"
```

## B.7 HITL：interrupt / resume

```python
from langgraph.types import Command, interrupt
def gate(state: IncidentState) -> dict:
    if state["risk_level"] == "L0":
        return {"approval": ApprovalDecision(auto=True), "status": "executing"}
    decision = interrupt({"plan": state["plan"], "risk": state["risk_level"]})
    return {"approval": ApprovalDecision(**decision), "status": "executing"}
```

- `interrupt()` 挂起、state 落 checkpoint，worker 释放；恢复 `Command(resume=decision)`，从挂起点继续。
- 审批台经 FastAPI 触发 resume（SSE 推送）；SLA 超时由独立 `sweeper` 扫描 `approvals.next_check_at` 发 `resume=escalate`。
- **两种恢复**：interrupt-resume（已完成节点不重跑）vs crash-recovery（重跑后续节点→execute 必须幂等）。审批细节见《11-HITL》。

## B.8 幂等执行节点

```python
async def execute(state, deps) -> dict:
    plan = state["plan"]; attempt = state["execution"].attempt if state.get("execution") else 0
    key = f"{state['incident_id']}:{plan.action_id}:{attempt}"
    if (cached := await deps.executed_store.get(key)) is not None:
        return {"execution": cached}
    if deps.dry_run: await deps.executor.dry_run(plan, key)
    result = await deps.executor.run(plan, idempotency_key=key)
    await deps.executed_store.put(key, result)
    return {"execution": result, "status": "verifying"}
```

## B.9 降级与错误路由

- 工具异常 → `degraded_sources`/`errors`，缺失该路证据继续（不阻断）。
- 结构化输出失败 → 兜底链 → degraded → 转人工。
- 关键节点硬失败 → `failed` → finalize/escalate；禁止裸 `except`。

## B.10 图构建骨架（含 compact）

```python
from langgraph.graph import StateGraph, START, END
def build_graph(deps) -> "CompiledGraph":
    g = StateGraph(IncidentState)
    for name, fn in [("ingest", ingest), ("triage", triage), ("dispatcher", dispatcher),
                     ("investigate", investigate_subgraph), ("compact", compact),
                     ("diagnose", diagnose), ("plan", plan), ("gate", gate),
                     ("execute", execute), ("verify", verify), ("finalize", finalize)]:
        g.add_node(name, fn)
    g.add_edge(START, "ingest")
    g.add_conditional_edges("ingest", route_after_ingest, ["triage", END])
    g.add_conditional_edges("triage", route_after_triage, ["dispatcher", END])
    g.add_conditional_edges("dispatcher", dispatch, ["investigate"])
    g.add_edge("investigate", "compact")
    g.add_edge("compact", "diagnose")
    g.add_conditional_edges("diagnose", route_after_diagnose, ["dispatcher", "plan", "escalate"])
    g.add_edge("plan", "gate")
    g.add_conditional_edges("gate", route_after_gate, ["execute", "finalize"])
    g.add_edge("execute", "verify")
    g.add_conditional_edges("verify", route_after_verify, ["finalize", "escalate"])
    g.add_edge("finalize", END)
    return g.compile(checkpointer=deps.checkpointer)
```

## B.11 评估门禁与版本

- 图版本变更发布前必须过 LangSmith 评估（数据集+指标门禁）；在途 thread 钉旧版本，新 incident 用新版本（MVP 简化）。

## B.12 关键机制索引（细节分流，避免重复）

| 机制 | 图内要点（本文） | 细节见 |
| --- | --- | --- |
| 上下文压缩（FR-13） | `compact` 节点在 investigate 与 diagnose 之间；写 `context` | 《09-Agent 层》上下文管理 / A.5 ContextState |
| 动态重规划（FR-4） | `diagnose` 触发 `plan_version++`，有界循环 | 《09-Agent 层》诊断 Agent |
| 多 Agent 契约（FR-3） | `dispatcher` 调度、`merge_evidence` 合并、失败隔离 | 《09-Agent 层》/ A.8 |
| RAG 检索（FR-5） | `plan` 内前置检索 | 《10-RAG》 |
| 失败分层定位（FR-11） | 节点级 span | 《12-可观测与安全》 |
| 异步/取消/DLQ（FR-14） | 队列驱动、sweeper 升级 | 《07-模型与工具层》《03 §8.6》 |

---

## 与其它文档边界

- 工具签名 → 接口文档（MCP Tool Specs）；表结构 → 《06》；各 Agent 逻辑 → 《09》；检索 → 《10》；审批 → 《11》；观测/安全 → 《12》。

## 参考

- LangGraph 1.x：StateGraph / Send / interrupt / Command / checkpointer（langgraph 1.2.24）。
- LangGraph persistence 文档（checkpoint 语义）。
- 本文由原 04-State 与 05-Graph 合并去重（2026-12-13）。
