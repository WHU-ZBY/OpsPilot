---
title: OpsPilot Agent 流程与 Graph 设计文档
version: v0.1
status: 草案（待评审）
date: 2026-11-23
tags:
  - opspilot/graph
  - langgraph
  - project/aiops
---

# OpsPilot Agent 流程与 Graph 设计文档

> [!abstract] 一句话
> 用 LangGraph **显式状态机**把告警处理串成可持久化、可中断、可恢复的长时工作流：`ingest → triage → dispatcher(并行调查) → diagnose → plan → gate(HITL) → execute → verify → finalize`。本文定义节点、边、条件路由、子图、并行 fan-out、有界循环、interrupt/resume 与降级路由。

> [!note] API 说明
> 文中 `Send` / `interrupt` / `Command` / `add_conditional_edges` 为 LangGraph 1.x 用法示意；具体签名需按锁定版本（langgraph 1.2.24）核对后回填。

---

## 1. 边界与依赖

- 字段与 reducer 见《State 设计》；工具签名见《MCP Tool Specs》；表结构见《数据与存储》。
- 本文只管**流程编排**：节点职责、路由、循环、中断、降级。

---

## 2. 设计原则

1. **纯函数节点**：无隐式 IO、不读全局、可单测可回放。
2. **显式路由**：所有分支用 conditional edges，不用隐式控制流。
3. **有界循环**：轮次 + token 预算双闸，绝不无限烧钱。
4. **子图隔离**：调查子图独立可测、可限流。
5. **中断即持久化**：HITL 用 `interrupt` 挂起，state 落 checkpoint。

---

## 3. 顶层节点清单

| 节点 | 职责 | 读 | 写 | 出口路由 |
| --- | --- | --- | --- | --- |
| `ingest` | 幂等去重、落 alert | alert 输入 | `incident_id`/`alert_ids` | → triage |
| `triage` | 规则降噪 + LLM 研判，聚合 incident | alert_ids | `triage`/`status` | 噪声→END；否则→dispatcher |
| `dispatcher` | Supervisor：决定并行调度哪些子 Agent | triage/evidence/rounds | （派发） | → 子图（fan-out） |
| `investigate` | 子图：logs / metrics 各自取证 | query/budget | `evidence`/`degraded_sources` | → diagnose |
| `diagnose` | 证据融合、假设排序、置信度 | evidence | `hypotheses`/`root_cause`/`confidence`/`rounds` | 不足→dispatcher；足够→plan |
| `plan` | Playbook RAG + 方案生成 + 风险分级 | root_cause/evidence | `plan`/`risk_level` | → gate |
| `gate` | HITL 审批（interrupt） | plan/risk_level | `approval`/`status` | L0→execute；人审→execute/reject |
| `execute` | 幂等执行（白名单 + dry-run） | approval/plan | `execution`/`status` | → verify |
| `verify` | 验证指标恢复，失败回滚 | execution | `verification`/`status` | 恢复→finalize；失败→rollback/escalate |
| `finalize` | 复盘报告、沉淀 Playbook、审计 | 全部 | `status`/`audit_ref` | → END |

---

## 4. 图拓扑

```text
START
  │
  ▼
[ingest] ──(噪声/静默)──────────────────────────────► END(dropped)
  │
  ▼
[triage]
  │
  ▼
[dispatcher] ──fan-out(Send)──┬───────────────┐
                              ▼               ▼
                       [investigate:logs] [investigate:metrics]   (并行子图)
                              └───────┬───────┘
                                      ▼ (merge_evidence reducer)
                                  [diagnose]
                                      │
                 (confidence<阈值 且 rounds<3 且 预算足)
                                      ├──────────────► 回 [dispatcher]
                                      ▼ (足够/预算尽)
                                   [plan]
                                      ▼
                                   [gate] ──L0────────────────┐
                                      │ interrupt(L1/L2)      │
                                      ▼                       ▼
                              (审批台 approve/edit/reject)  [execute]
                                      └───────────────────────┤
                                                              ▼
                                                          [verify]
                                                              │
                                       (未恢复) rollback ─────┤
                                                              ▼
                                                          [finalize] ──► END
```

---

## 5. 条件路由规则

| 决策点 | 条件 | 去向 |
| --- | --- | --- |
| triage 后 | 判为噪声/静默/重复 | END（标记 dropped，审计留痕） |
| triage 后 | 有效 incident | dispatcher |
| diagnose 后 | `confidence >= 阈值` 或 预算耗尽 或 `rounds >= 3` | plan |
| diagnose 后 | 证据不足且 `rounds < 3` 且 预算充足 | 回 dispatcher（有界补充调查） |
| gate | `risk_level == "L0"` | execute（自动） |
| gate | `L1/L2` + approve | execute |
| gate | `L1/L2` + reject | finalize(rejected) |
| gate | edit | 重校验 plan（schema + 风险重分级）→ gate |
| verify | 指标恢复 | finalize |
| verify | 未恢复 | 按 action 回滚矩阵回滚 → 若仍失败 escalate |

> 预算耗尽 / 轮次用尽 / 持续不收敛 → `status="escalated"`，转人工并**附带已收集证据**。

---

## 6. 调查子图（Supervisor + 并行 fan-out）

- `dispatcher` 用 `Send` API 并行派发 logs / metrics 子图（map-reduce 模式）。
- 每个子图内部可有**自己的小 ReAct 循环**（查询工具 → 产出 Evidence），并有独立轮次上限。
- 子图结果经父图 `merge_evidence` reducer 合并（见 State §4）。

```python
from langgraph.types import Send

def dispatch(state: IncidentState) -> list[Send]:
    base = {"incident_id": state["incident_id"], "triage": state["triage"]}
    return [
        Send("investigate", {**base, "source": "logs", "budget": 8000}),
        Send("investigate", {**base, "source": "metrics", "budget": 8000}),
    ]

# builder.add_conditional_edges("dispatcher", dispatch, ["investigate"])
```

> 说明：`Send` 的输入是**子图 state**，输出经 reducer 回到父 state；子图与父图字段映射见 State §8。

---

## 7. 有界调查循环

三道闸，任一触发即收敛：

1. **轮次上限**：`investigation_rounds >= 3`。
2. **token 预算**：`token_spent >= per_incident_budget`（litellm 回调记账）。
3. **置信度阈值**：`confidence >= threshold`。

```python
MAX_ROUNDS = 3
CONF_THRESHOLD = 0.7
BUDGET = 60_000

def route_after_diagnose(state: IncidentState) -> str:
    if state["confidence"] >= CONF_THRESHOLD:
        return "plan"
    if state["investigation_rounds"] >= MAX_ROUNDS or state["token_spent"] >= BUDGET:
        return "escalate"  # 转人工，附已收集证据
    return "dispatcher"
```

---

## 8. HITL：interrupt / resume

```python
from langgraph.types import Command, interrupt

def gate(state: IncidentState) -> dict:
    if state["risk_level"] == "L0":
        return {"approval": ApprovalDecision(auto=True), "status": "executing"}
    decision = interrupt({"plan": state["plan"], "risk": state["risk_level"]})
    # decision 形如 {"action": "approve"|"edit"|"reject", ...}
    return {"approval": ApprovalDecision(**decision), "status": "executing"}
```

- `interrupt()` 挂起，state 写入 checkpoint；**worker 释放**，不阻塞。
- 恢复：外部以 `Command(resume=decision)` 继续；**从挂起点继续，已完成节点不重跑**。
- 审批台通过 FastAPI 端点触发 resume（SSE 推送推理过程）。
- **SLA 超时**：独立 `sweeper` 进程扫描 `approvals.next_check_at`，到点发 `Command(resume=escalate)`。

> [!warning] 两种"恢复"别混淆
> - **interrupt-resume**：挂起点继续，已完成节点不重跑。
> - **crash-recovery**：从最近 checkpoint **重跑后续节点**——因此 `execute` 必须幂等。

---

## 9. 幂等执行节点

```python
async def execute(state: IncidentState, deps: Deps) -> dict:
    plan = state["plan"]
    attempt = state["execution"].attempt if state.get("execution") else 0  # 确定性
    key = f"{state['incident_id']}:{plan.action_id}:{attempt}"
    cached = await deps.executed_store.get(key)
    if cached is not None:
        return {"execution": cached}           # 已执行，重放安全
    if deps.dry_run:
        await deps.executor.dry_run(plan, key)
    result = await deps.executor.run(plan, idempotency_key=key)  # 下游也需幂等
    await deps.executed_store.put(key, result)
    return {"execution": result, "status": "verifying"}
```

---

## 10. 降级与错误路由

- **工具异常**：节点捕获 → `degraded_sources += [source]`、`errors += [...]`；**不中断主链**，缺失该路证据继续。
- **结构化输出失败**：兜底链 → repair → 仍失败置 `degraded` → 转人工。
- **关键节点硬失败**（如 plan 无法生成）：`status="failed"` → finalize(failed)/escalate。
- 禁止裸 `except`；异常分层：工具层 → 节点 → state 标记。

---

## 11. 图构建骨架

```python
from langgraph.graph import StateGraph, START, END

def build_graph(deps: Deps) -> "CompiledGraph":
    g = StateGraph(IncidentState)
    g.add_node("ingest", ingest)
    g.add_node("triage", triage)
    g.add_node("dispatcher", dispatcher)
    g.add_node("investigate", investigate_subgraph)   # 子图
    g.add_node("diagnose", diagnose)
    g.add_node("plan", plan)
    g.add_node("gate", gate)
    g.add_node("execute", execute)
    g.add_node("verify", verify)
    g.add_node("finalize", finalize)

    g.add_edge(START, "ingest")
    g.add_conditional_edges("ingest", route_after_ingest, ["triage", END])
    g.add_conditional_edges("triage", route_after_triage, ["dispatcher", END])
    g.add_conditional_edges("dispatcher", dispatch, ["investigate"])
    g.add_edge("investigate", "diagnose")
    g.add_conditional_edges("diagnose", route_after_diagnose, ["dispatcher", "plan", "escalate"])
    g.add_edge("plan", "gate")
    g.add_conditional_edges("gate", route_after_gate, ["execute", "finalize"])
    g.add_edge("execute", "verify")
    g.add_conditional_edges("verify", route_after_verify, ["finalize", "escalate"])
    g.add_edge("finalize", END)

    return g.compile(checkpointer=deps.checkpointer)
```

---

## 12. 评估门禁与版本

- 图版本变更（节点/路由/prompt 改动）发布前必须过 LangSmith 评估（数据集 + 指标门禁）。
- 门禁通过才发布新版本；**在途 thread 钉住旧版本**，新 incident 用新版本（MVP 简化策略）。
- 评估脚本与门禁规则见《评估与测试设计》。

---

## 13. 面试可讲点

1. 为什么显式状态机而非 AgentExecutor——**HITL 持久化挂起是合规硬约束，不是偏好**。
2. 并行 fan-out 用 `Send` + reducer 解决合并。
3. interrupt-resume 与 crash-recovery 的语义差异，及为何 execute 必须幂等。
4. 有界循环如何同时用轮次 + token 预算防烧钱。
5. 降级路由：单路证据缺失不阻断主链。

---

## 14. 与后续文档接口

- 《MCP Tool Specs》：`investigate` 子图调用的工具签名与返回→Evidence 转换。
- 《数据与存储》：executed_store / approvals / audit 表。
- 《Prompt 库》：各节点的 prompt 与输出 Schema。
- 《评估与测试》：注入故障用例、图版本门禁。
