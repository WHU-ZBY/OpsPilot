---
title: OpsPilot State 设计文档
version: v0.1
status: 草案（待评审）
date: 2026-11-23
tags:
  - opspilot/state
  - langgraph
  - project/aiops
---

# OpsPilot State 设计文档

> [!abstract] 一句话
> State 是 LangGraph 图的**共享内存**，也是 checkpoint 的**序列化对象**。本文定义：字段与类型、reducer 语义、序列化边界、并行 fan-out 合并、子图契约、checkpoint 瘦身、schema 演进。它是 Graph 文档与数据文档之间的地基。

---

## 1. 边界与依赖

- 本文定义 **State 结构**；节点实现见《Agent 流程与 Graph 设计》；表结构见《数据与存储设计》。
- 硬约束：State 必须**可 JSON 序列化**（checkpoint 落 Postgres），且必须**足够小**（否则恢复慢、interrupt 变重）。

---

## 2. 设计原则

1. **瘦身**：State 只放"控制状态 + 摘要 + 指针"，原始日志/指标序列外置到业务表或 blob。
2. **reducer 驱动**：任何"会被并行节点或多次写入"的字段，必须显式声明 reducer。
3. **可序列化**：只放 Pydantic / dict / list / 基础类型 / enum / datetime；禁止连接、客户端、大对象。
4. **纯数据**：State 不持有行为与 IO。
5. **显式演进**：字段可增不轻删；带 `state_version` 与迁移策略。

---

## 3. State 总览（TypedDict + Annotated reducer）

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
    if len(merged) > cap:  # 保留高置信 + 最近的证据，防 state 膨胀
        merged = sorted(merged, key=lambda e: (e.confidence, e.ts), reverse=True)[:cap]
    return merged


def merge_sources(left: list[str], right: list[str]) -> list[str]:
    return sorted(set(left) | set(right))


class IncidentState(TypedDict, total=False):
    # —— 身份 ——
    incident_id: str
    thread_id: str
    alert_ids: list[str]
    state_version: int

    # —— 降噪研判 ——
    triage: TriageResult | None

    # —— 调查（并行写入，必须有 reducer）——
    evidence: Annotated[list[Evidence], merge_evidence]
    investigation_rounds: Annotated[int, operator.add]
    token_spent: Annotated[int, operator.add]
    degraded_sources: Annotated[list[str], merge_sources]

    # —— 诊断（单一写者，覆盖）——
    hypotheses: list[Hypothesis]
    root_cause: Hypothesis | None
    confidence: float
    plan_version: int

    # —— 上下文 / 记忆（compact / finalize 写）——
    context: ContextState | None
    memory_refs: list[str]

    # —— 方案 / 审批 / 执行 / 验证（单一写者）——
    plan: ActionPlan | None
    risk_level: Literal["L0", "L1", "L2"] | None
    approval: ApprovalDecision | None
    execution: ExecutionResult | None
    verification: VerificationResult | None

    # —— 控制 ——
    status: Literal[
        "triage", "investigating", "diagnosed", "awaiting_approval",
        "executing", "verifying", "done", "escalated", "failed",
    ]
    errors: Annotated[list[NodeError], operator.add]
    audit_ref: str | None
```

### 字段职责表

| 字段 | 类型 | reducer | 写者 | 读者 | 序列化注意 |
| --- | --- | --- | --- | --- | --- |
| `incident_id` / `thread_id` | str | 无（单写） | ingest | 全部 | — |
| `triage` | TriageResult | 无 | triage | dispatcher | 摘要级 |
| `evidence` | list[Evidence] | **merge_evidence** | logs/metrics 子图 | diagnose/plan | 摘要+指针，非原文 |
| `investigation_rounds` | int | **operator.add** | diagnose | diagnose/route | — |
| `token_spent` | int | **operator.add** | 各 LLM 节点 | 预算判定 | — |
| `degraded_sources` | list[str] | **merge_sources** | 子图 | diagnose/route | — |
| `hypotheses` / `root_cause` / `confidence` | — | 无（单写） | diagnose | plan | — |
| `plan_version` | int | 无（单写） | diagnose/plan | 路由/审计 | 单调递增，重规划版本 |
| `context` | ContextState | 无（单写） | compact | 各 LLM 节点 | 摘要+保留项，原文外置 |
| `memory_refs` | list[str] | 无 | finalize | plan | 指针，非正文 |
| `plan` / `risk_level` | ActionPlan / enum | 无 | plan | gate | plan 精简，参数结构化 |
| `approval` | ApprovalDecision | 无 | gate | execute | — |
| `execution` / `verification` | — | 无 | execute/verify | verify/finalize | 结果摘要 |
| `status` | enum | 无（单写） | 各节点 | 路由 | — |
| `errors` | list[NodeError] | **operator.add** | 任意节点 | finalize | 截断 |

---

## 4. reducer 详解（关键设计）

### 4.1 为什么并行必须用 reducer
logs 与 metrics 子图在**同一超步并行**执行、都向 `evidence` 追加。若无 reducer，LangGraph 会抛 `InvalidUpdateError`（同一 key 被多节点并发更新）；若有 reducer，则按声明的函数合并，避免后写覆盖先写（lost update）。

### 4.2 `merge_evidence` 的三件事
1. **去重**：以 `evidence_id` 为键（命名 `<source>-<hash>`，见 §5），防止两路撞号重复。
2. **排序**：按 `ts`，保证证据链时序可读。
3. **上限**：超过 cap（200）按 (confidence, ts) 保留高分近因，**主动防止 state 膨胀**——这是 checkpoint 性能的生命线。

### 4.3 累加器
`investigation_rounds` / `token_spent` 用 `operator.add`，天然支持"多轮 + 并行"的累加语义。

### 4.4 集合语义
`degraded_sources` 用集合并集，去重排序，记录"哪路取证失败"。

### 4.5 覆盖型字段
`plan`/`root_cause`/`status` 等是"单一写者 + 覆盖"，无需 reducer；但必须保证**同一超步只有一个节点写它**，否则要么加 reducer 要么拆节点。

---

## 5. Evidence 模型（引用校验的基础）

```python
from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


class Evidence(BaseModel):
    evidence_id: str                      # 全局唯一：<source_type>-<hash>
    source_type: Literal["log", "metric", "topology", "git", "playbook"]
    source_ref: str                       # 日志行/指标序列 id/commit hash
    snippet: str = Field(max_length=512)  # 摘要，非原文
    ts: datetime
    confidence: float = Field(ge=0, le=1)
    agent: Literal["logs", "metrics", "dispatcher"]
    payload_ref: str | None = None        # 原文指针（domain 表 / blob），不内联
```

> [!important] grounding / 引用校验
> `diagnose` / `plan` 的输出若引用 `evidence_id`，必须在该 state 的 `evidence` 集合中**真实存在**，否则拒绝该结论（防幻觉）。这是"无证据引用即拒绝"的落地机制。

### 5.1 ContextState（上下文压缩状态，FR-13）

```python
class ContextState(BaseModel):
    token_budget: int
    retained: dict[str, str]   # 目标/约束/否定条件/未完成项等结构化保留
    summary: str               # 过程摘要（有损）
    evidence_ids: list[str]    # 保留的证据引用
    payload_refs: list[str]    # 原文指针，可回查
    compaction_count: int
```

- 由 `compact` 节点写；**原文不内联**，只存 `payload_refs`（呼应 §7 瘦身）。
- 压缩后校验 `retained` 关键字段存在；缺失则回读原文或转人工。

---

## 6. 序列化边界

| 能进 State | 不能进 State |
| --- | --- |
| Pydantic 模型（json 可序列化） | DB 连接、连接池 |
| TypedDict / dict / list | httpx / LLM client |
| str / int / float / bool / None | 不可 JSON 序列化对象 |
| enum / Literal | 大段日志原文（>数 KB） |
| datetime（配序列化器） | 二进制 / 文件句柄 |

- Postgres saver 的序列化格式（JSON / msgpack）需按版本核实；Pydantic 统一走 `model_dump(mode="json")`。
- **原则**：能派生就不存（如 `idempotency_key` 由字段派生）；能外置就外置（原文进 `payload_ref`）。

---

## 7. checkpoint 瘦身与大小控制

- 量级估算：单条 Evidence ≈ 300B，cap 200 → ≈ 60KB；再加少量控制字段，单 checkpoint 控制在**百 KB 内**。
- 反模式：把 messages 全量堆在顶层、把日志原文塞进 evidence——会让 checkpoint 到 MB 级，恢复变慢。
- 子 Agent 的"对话 scratchpad"保留在**子图局部**，不污染顶层 State。
- 监控：checkpoint 大小 / 写入延迟纳入观测指标。

---

## 8. 子图 State 契约（父 ↔ 子）

- 子图有**自己的精简 State**（如 logs 子图只关心 `query` / `budget` / `evidence_out`）。
- 父图 `dispatcher` 构造子图输入（`incident_id`、`query`、`budget`），子图回传 `Evidence` 列表，经 `merge_evidence` 合并回父 State。
- 字段共享策略：父/子同名字段可直接共享；不同名用显式输入/输出映射。
- 隔离收益：子图可独立单测、独立回放、独立限流。

---

## 9. 幂等相关 State

- `execute` 的 `attempt` 必须来自**确定性 state**（如 `execution.attempt`），在调用副作用**之前**固定。
- `idempotency_key = incident_id + action_id + attempt` **由字段派生，不单独存**，避免两份真相不一致。
- 禁止在节点内自增 attempt（重放会变值 → key 变 → 副作用重复）。

---

## 10. schema 演进与旧 checkpoint

- 加字段：给默认值（`total=False` + 默认 reducer），旧 checkpoint 反序列化时缺失字段按默认处理。
- 不删字段：标记 deprecated，保留读兼容。
- `state_version`：恢复时执行迁移函数；评估门禁/上线前先跑迁移脚本验证。

---

## 11. 不变量与校验

- `status == "awaiting_approval"` ⇒ 必有 `plan` 且 `risk_level` 非空。
- `status == "diagnosed"` ⇒ `root_cause` 非空且其引用的 `evidence_id` 均存在。
- 关键节点后做断言/Pydantic validator；违反即置 `degraded` 并转人工，而非静默继续。

---

## 12. 设计要点

1. 为什么用 `TypedDict + Annotated reducer` 而非 dataclass / 纯 dict。
2. reducer 如何解决并行 fan-out 的 lost update 与 `InvalidUpdateError`。
3. 为什么 State 不能放大对象——checkpoint 序列化与恢复性能。
4. 引用校验（grounding）如何防"无证据的根因"。

---

## 13. 与后续文档接口

- 《Agent 流程与 Graph》：每个节点读/写哪些字段。
- 《数据与存储》：`payload_ref` 指向的表/blob、evidence 原文存储。
- 《MCP Tool Specs》：子 Agent 调用的工具返回如何转成 `Evidence`。
