---
title: OpsPilot Agent 运行时设计（State + Graph）
module: Agent 运行时（State + Graph）
doc_id: OPSPILOT-RUNTIME
version: v0.2
date: 2026-12-13
owner: zby
status: 草案(内部)
tags: [opspilot/runtime, opspilot/state, opspilot/graph, langgraph, project/aiops]
---

# OpsPilot Agent 运行时设计（State + Graph）

> 合并 State（共享内存/数据契约）与 Graph（控制流/运行时）。各 Agent 内部逻辑见《09》；检索见《10》；审批见《11》；观测/安全见《12》；表结构见《06》。

## 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
| --- | --- | --- | --- |
| v0.1 | 2026-12-13 | zby | 合并 04-State 与 05-Graph，层级化重排 |
| v0.2 | 2026-12-13 | zby | 补充 State 分区图、图拓扑、子图、HITL 时序、幂等执行流程图；统一「预算/轮次尽 → escalated」 |

## 1 引言

### 1.1 编写目的
定义图的共享内存（State）与控制流（Graph），作为 Agent 运行时的数据与流程契约。

### 1.2 背景
Agent = 长时有状态工作流；State 是 checkpoint 的序列化对象，Graph 决定节点/路由/HITL/恢复。

### 1.3 术语与参考
State/checkpoint/reducer/fan-out/interrupt；LangGraph 1.x 文档。

## 2 State（数据契约）

### 2.1 边界与原则
State 是共享内存 + checkpoint 序列化对象；必须可 JSON 序列化且足够小。原则：瘦身 / reducer 驱动 / 可序列化 / 纯数据 / 显式演进（state_version）。

### 2.2 总览（TypedDict + Annotated reducer）

```python
from __future__ import annotations
import operator
from typing import Annotated, Literal, TypedDict
from opspilot.models import (ActionPlan, ApprovalDecision, ContextState, Evidence,
    ExecutionResult, Hypothesis, NodeError, TriageResult, VerificationResult)

def merge_evidence(left, right):
    by_id = {e.evidence_id: e for e in left}
    for e in right: by_id.setdefault(e.evidence_id, e)
    merged = sorted(by_id.values(), key=lambda e: e.ts)
    return sorted(merged, key=lambda e: (e.confidence, e.ts), reverse=True)[:200] if len(merged) > 200 else merged

def merge_sources(left, right): return sorted(set(left) | set(right))

class IncidentState(TypedDict, total=False):
    incident_id: str; thread_id: str; alert_ids: list[str]; state_version: int
    triage: TriageResult | None
    evidence: Annotated[list[Evidence], merge_evidence]
    investigation_rounds: Annotated[int, operator.add]
    token_spent: Annotated[int, operator.add]
    degraded_sources: Annotated[list[str], merge_sources]
    hypotheses: list[Hypothesis]; root_cause: Hypothesis | None; confidence: float; plan_version: int
    context: ContextState | None; memory_refs: list[str]
    plan: ActionPlan | None
    risk_level: Literal["L0", "L1", "L2"] | None
    approval: ApprovalDecision | None
    execution: ExecutionResult | None; verification: VerificationResult | None
    status: Literal["triage","investigating","diagnosed","awaiting_approval","executing","verifying","done","escalated","failed"]
    errors: Annotated[list[NodeError], operator.add]; audit_ref: str | None
```

**图 2-1　State 字段分区（按写入阶段）**

```mermaid
flowchart TB
  subgraph CORE["标识 / 流程控制"]
    direction LR
    C1["incident_id · thread_id"]
    C2["alert_ids · state_version · status"]
  end
  subgraph TRI["triage 产物"]
    T1["triage: TriageResult"]
  end
  subgraph INV["investigating 产物（reducer 合并）"]
    direction LR
    V1["evidence[] · investigation_rounds"]
    V2["token_spent · degraded_sources"]
  end
  subgraph DIAG["diagnose 产物"]
    direction LR
    D1["hypotheses[] · root_cause · confidence"]
    D2["plan_version"]
  end
  subgraph CTX["上下文"]
    X1["context: ContextState · memory_refs"]
  end
  subgraph PLAN["方案 / 审批"]
    P1["plan · risk_level · approval"]
  end
  subgraph EXE["执行 / 验证"]
    E1["execution · verification"]
  end
  subgraph COM["公共"]
    M1["errors[] · audit_ref"]
  end
  C2 --> T1 --> V1 --> D1 --> X1 --> P1 --> E1
```

### 2.3 字段职责表

| 字段 | reducer | 写者 | 读者 | 序列化 |
| --- | --- | --- | --- | --- |
| evidence | merge_evidence | 子图 | diagnose/plan | 摘要+指针 |
| investigation_rounds/token_spent | operator.add | 子图/diagnose | 路由/预算 | — |
| degraded_sources | merge_sources | 子图 | diagnose/route | — |
| root_cause/confidence | 无(单写) | diagnose | plan | — |
| plan_version | 无(单写) | diagnose/plan | 路由/审计 | 单调递增 |
| context | 无(单写) | compact | LLM 节点 | 摘要+保留项 |
| plan/risk_level | 无 | plan | gate | 参数结构化 |
| status | 无(单写) | 各节点 | 路由 | — |
| errors | operator.add | 任意 | finalize | 截断 |

### 2.4 reducer 详解
并行必用 reducer（否则 InvalidUpdateError/lost update）；`merge_evidence` 去重+排序+cap200；累加用 operator.add；集合并集；覆盖型单写。

### 2.5 Evidence 与 ContextState

```python
class Evidence(BaseModel):
    evidence_id: str; source_type: Literal["log","metric","topology","git","playbook"]
    source_ref: str; snippet: str = Field(max_length=512); ts: datetime
    confidence: float = Field(ge=0, le=1); agent: Literal["logs","metrics","dispatcher"]
    payload_ref: str | None = None

class ContextState(BaseModel):
    token_budget: int; retained: dict[str, str]; summary: str
    evidence_ids: list[str]; payload_refs: list[str]; compaction_count: int
```
grounding：引用的 evidence_id 必须存在，否则拒绝。

### 2.6 序列化边界
能进：Pydantic/TypedDict/基础类型/enum/datetime；不能进：连接/客户端/大段原文。能派生不存（幂等键）。

### 2.7 checkpoint 瘦身
单 Evidence≈300B，cap200≈60KB；反模式堆 messages/原文；scratchpad 留子图；监控大小/写入延迟。

### 2.8 子图 State 契约
子图精简 State（query/budget/evidence_out）；父 dispatcher 构造输入，子图回传 Evidence 经 merge_evidence 合并；同名字段共享/异名映射。

### 2.9 幂等 / schema 演进 / 不变量
attempt 确定性派生，副作用前固定；加字段给默认、state_version 迁移；不变量（awaiting_approval⇒plan+risk；diagnosed⇒root_cause 引用存在）。

## 3 Graph（控制流 / 运行时）

### 3.1 边界与原则
只管流程编排；纯函数节点/显式路由/有界循环/子图隔离/中断即持久化。

### 3.2 顶层节点清单

| 节点 | 职责 | 出口 |
| --- | --- | --- |
| ingest | 幂等去重落 alert | → triage |
| triage | 降噪+研判聚合 | 噪声→END；→dispatcher |
| dispatcher | Coordinator 调度 | → 子图 |
| investigate | 子图取证 | → compact |
| compact | 上下文压缩 | → diagnose |
| diagnose | 融合/置信度/重规划 | 不足→dispatcher；足→plan；尽→escalated |
| plan | 混合检索+方案+分级 | → gate |
| gate | HITL 审批 | L0→execute；人审 |
| execute | 幂等执行 | → verify |
| verify | 恢复/回滚 | → finalize/escalate |
| finalize | 复盘/记忆/审计 | → END |

### 3.3 图拓扑（含 compact）

```mermaid
flowchart TD
  S0([START]) --> ING[ingest]
  ING -->|噪声| EO([END])
  ING -->|有效| TRI[triage]
  TRI --> DIS[dispatcher]
  DIS -->|Send fan-out| IL["investigate(logs)"]
  DIS -->|Send fan-out| IM["investigate(metrics)"]
  IL --> MRG[[merge]]
  IM --> MRG
  MRG --> CMP[compact]
  CMP --> DIA[diagnose]
  DIA -->|不足 且 轮次<3 且 预算足| DIS
  DIA -->|置信足够| PLN[plan]
  DIA -->|轮次/预算尽| ESC([escalated])
  PLN --> GATE[gate]
  GATE -->|L0| EXE[execute]
  GATE -->|L1/L2| APR{{interrupt 审批}}
  APR -->|approve| EXE
  APR -->|reject| FIN[finalize]
  EXE --> VER[verify]
  VER -->|恢复| FIN
  VER -->|失败| RB[rollback]
  RB --> ESC
  FIN --> FEND([END])
```

**图 3-1　顶层图拓扑**：ingest→triage→dispatcher 并行取证→compact→diagnose；诊断不足回探（<3 轮且预算足），置信足够出方案，轮次/预算尽转人工。

### 3.4 条件路由
triage 噪声→END；diagnose 不足且未达闸→回 dispatcher，置信足够→plan，轮次/预算尽→escalated；gate L0→execute，approve→execute，reject→finalize；verify 恢复→finalize，失败→rollback→escalated。

### 3.5 调查子图（Coordinator + 并行 fan-out）

```python
from langgraph.types import Send
def dispatch(state):
    base = {"incident_id": state["incident_id"], "triage": state["triage"]}
    return [Send("investigate", {**base, "source": s, "budget": 8000}) for s in ("logs","metrics")]
```

**图 3-2　调查子图内部（ReAct + 失败隔离）**

```mermaid
flowchart TD
  IN0["dispatcher 构造子图输入 {query, budget}"] --> P["规划下一步（ReAct）"]
  P --> T["调用只读工具"]
  T -->|成功| O["观察结果 / 更新 scratchpad"]
  T -->|异常/超时| D["标记 degraded_source"]
  O --> Q{"预算未尽且证据不足?"}
  Q -->|是| P
  Q -->|否| OUT["产出 Evidence[]"]
  D --> OUT2["产出空 Evidence + degraded"]
  OUT --> RET["回父图，经 merge_evidence 合并"]
  OUT2 --> RET
```

### 3.6 有界调查循环
三闸：rounds≥3 / token≥预算 / confidence≥阈值；否则 escalate 附证据。

### 3.7 HITL：interrupt / resume

```python
from langgraph.types import Command, interrupt

def gate(state):
    # 不变量：interrupt() 之前不得有副作用（resume 会从节点开头重跑这段）
    if state["risk_level"] == "L0":
        return {"approval": ApprovalDecision(auto=True), "status": "executing"}
    decision = ApprovalDecision(**interrupt(
        {"plan": state["plan"], "risk": state["risk_level"]},
        response_schema=ApprovalDecision,   # 需 langgraph>=1.2.12
    ))
    return {"approval": decision, "status": _next_status(decision.action)}
```
条件边按 `approval.action` 路由：`approve`→execute；`edit`→apply_edit(重校验+重分级)→gate（回环）；`reject`→finalize(rejected)；`escalate`→finalize(escalated)。

**resume 语义（重要）**：`Command(resume=...)` 会让被挂起节点**从头重跑**，`interrupt()` 之前的代码会再执行一次——所以 `gate` 在 `interrupt()` 前必须无副作用，审计/SSE 推送放在 resume 之后。同一 thread 的重复 resume（双击）须先经 approvals 条件更新抢锁（《11》§7.3）保证只生效一次；`execute` 仍靠幂等键兜底。

**图 3-3　HITL 审批时序（interrupt / resume）**

```mermaid
sequenceDiagram
  participant P as Planner/Graph
  participant G as Gate
  participant CP as Checkpointer(Postgres)
  participant API as 审批台(FastAPI)
  participant SRE as SRE / on-call
  P->>G: plan + risk_level(L1/L2)
  G->>G: interrupt(payload)
  G->>CP: 落 checkpoint（挂起）
  Note over CP: thread 冻结，等待 resume
  API->>CP: 查询待审批（approvals.next_check_at）
  SRE->>API: approve / edit / reject
  API->>G: Command(resume=decision)
  G->>CP: 加载 checkpoint，从挂起点继续
  G-->>P: 返回 ApprovalDecision
  Note over G,CP: 超时由 sweeper 扫描升级/取消
```

### 3.8 幂等执行节点
attempt 来自确定性 state；key=incident+action+attempt；查 executed_store→dry-run→执行→记录。

**图 3-4　幂等执行流程**

```mermaid
flowchart TD
  S["execute(action, attempt)"] --> K["key = incident+action+attempt"]
  K --> C{"executed_store 命中?"}
  C -->|是| R["复用既有 result（幂等返回）"]
  C -->|否| DR["dry-run 校验（参数/权限/影响面）"]
  DR -->|不通过| RJ["拒绝 → 转人工 / escalate"]
  DR -->|通过| EX["沙箱内执行（白名单）"]
  EX --> REC["记录 executed_store + 审计"]
  REC --> V["→ verify"]
```

### 3.9 降级与错误路由
工具异常→degraded 继续；结构化失败→转人工；关键失败→failed→finalize/escalate；禁止裸 except。

### 3.10 图构建骨架（含 compact）
节点含 ingest/triage/dispatcher/investigate/compact/diagnose/plan/gate/execute/verify/finalize；边 investigate→compact→diagnose；compile(checkpointer)。

### 3.11 评估门禁与版本
图版本变更须过评估（Langfuse 默认 / LangSmith 可选）再发布；本期采用排空后切换（在途 thread 先到终态），多版本共存/在途迁移列二期。

### 3.12 关键机制索引

| 机制 | 图内要点 | 细节见 |
| --- | --- | --- |
| 上下文压缩(FR-13) | compact 节点 | 《09》上下文管理 / 2.5 |
| 动态重规划(FR-4) | diagnose 触发 plan_version++ | 《09》诊断 |
| 多 Agent 契约(FR-3) | dispatcher+merge+失败隔离 | 《09》/ 2.8 |
| RAG(FR-5) | plan 前置检索 | 《10》 |
| 失败分层(FR-11) | 节点级 span | 《12》 |
| 异步/取消/DLQ(FR-14) | 队列+sweeper | 《07》《03》 |

## 4 与其它文档边界
工具签名→接口文档；各 Agent 逻辑→《09》；检索→《10》；审批→《11》；观测/安全→《12》；表结构→《06》。

## 5 参考
LangGraph 1.x（StateGraph/Send/interrupt/Command/checkpointer, langgraph 1.2.24）；LangGraph persistence；原 04-State 与 05-Graph 合并（2026-12-13）。
