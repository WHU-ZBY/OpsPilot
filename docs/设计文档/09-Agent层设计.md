---
title: OpsPilot Agent 层设计
version: v0.1
status: 草案（待评审）
date: 2026-12-13
tags:
  - opspilot/agent
  - project/aiops
---

# OpsPilot Agent 层设计

> [!abstract] 边界
> 覆盖**调查子 Agent（logs/metrics）+ 诊断 Agent + 规划 Agent + 上下文管理 + 记忆策略**。
> 图节点/路由/循环/HITL 的**流程**见《04-Agent 运行时》；State 字段见《04-Agent 运行时》；RAG 算法见《10-RAG》；审批分级见《11-HITL》。

---

## 1. 设计原则

1. **调查用 ReAct**：观察→决策→行动→写回，节点纯函数、可回放。
2. **证据落地（evidence-grounded）**：任何根因/方案结论必须引用 `Evidence`，无引用即拒绝。
3. **计划-执行-重规划**：处置走 Plan-Execute-Replan，重规划有触发条件与版本。
4. **单 Agent 基线优先**：多 Agent 有明确收益才用，保留单 Agent 对照。
5. **上下文有损可控**：压缩保留结构化关键状态，原文可回查。

---

## 2. 参考与对标

| 参考 | 借鉴点 |
| --- | --- |
| **Holmes**（Evidence-Grounded LLM Agent, 可审计调查） | 证据链 + 可审计调查过程 |
| **PRIME**（Verifiable Evidence-Grounded Reasoning / chain-of-verification） | 结论必须绑定可验证证据、引用校验 |
| Plan-and-Execute-**Replan** vs **ReAct** 范式 | 调查用 ReAct；处置用 Plan-Execute-Replan |
| Single vs Multi-Agent 工程权衡 | 先单 Agent 基线，多 Agent 看并行/隔离收益 |

---

## 3. 结构总览

- **Coordinator（dispatcher）**负责调度与合并（见《04-Agent 运行时》）；本层描述各 Agent **内部逻辑**。
- 调查：`logs` / `metrics` 子 Agent 并行（《04-Agent 运行时》Graph·调查子图）；诊断、规划为主链节点。

---

## 4. 调查子 Agent（logs / metrics）

- **契约**：输入 `{incident_id, source, query, budget, output_schema=Evidence[]}`；输出 `Evidence` 列表。
- **内部循环**：构造查询 → 调只读工具 → 观察结果 → 提取 `Evidence` → （足够/预算尽）输出。
- **证据产出**：`Evidence`（见《04-Agent 运行时》State·Evidence），原文进 `payload_ref`，不内联。
- **失败隔离**：超时/失败 → 空证据 + `degraded_sources`（《04-Agent 运行时》Graph·降级路由），不阻断主链。
- **单 Agent 基线**：同一工具集下用"单 Agent 调查"作对照实现（见 §9）。

---

## 5. 诊断 Agent（Diagnoser）

- **融合**：多路 evidence → 假设生成与排序 → `confidence`。
- **grounding / 引用校验**：结论引用的 `evidence_id` 必须在该 incident 的 `evidence` 集合真实存在，否则拒绝（《04-Agent 运行时》State·Evidence）。
- **有界补充调查**：`confidence < 阈值` 且 `rounds < 3` 且预算足 → 回 Coordinator（《04-Agent 运行时》Graph·有界循环）；否则转人工。
- **动态重规划**：`plan_version += 1`；触发条件（证据冲突 / 新依赖 / 约束冲突 / 工具不可用 / 预算临界）；保留已完成产物、作废步骤留痕（《04-Agent 运行时》Graph·重规划）。

---

## 6. 规划 Agent（Planner）

- **输入**：`root_cause` + RAG 检索证据（10）→ 生成结构化 `ActionPlan`。
- **风险分级**：自动判定 L0/L1/L2（细则见 11）；标注 `dry_run` 需求。
- **结构化输出**：Pydantic 契约；解析失败 → 转人工（07 §4）。

---

## 7. 上下文管理（Context Manager）

- **触发**：LLM 调用前 token 接近预算 / 阶段结束 / 工具输出暴增 / 切换模型窗口。
- **结构化保留**：目标/约束/否定条件/证据 ID/未完成项写入 `context.retained`（《04-Agent 运行时》State·ContextState）。
- **原文可回查**：只留摘要 + `payload_ref`。
- **压缩后校验**：规则校验关键字段存在；必要时回放验证。
- **参考**：LLM 式摘要**有损**，故以"结构化保留 + 原文回查"兜底（见《04-Agent 运行时》Graph·上下文压缩）。

---

## 8. 记忆策略

| 层 | 内容 | 存储 |
| --- | --- | --- |
| 短期 | 当前任务状态/证据/计划 | State（《04-Agent 运行时》）+ checkpoint |
| 长期 | 历史 incident 案例、Playbook、偏好 | `memory` / `playbooks`（06） |

- 写入受控：带**来源/置信度/过期**，不把模型猜测写成事实；按需检索；可删除。

---

## 9. 单 / 多 Agent 取舍与基线

- **默认**：单 Agent + 工具 + 状态机 可覆盖多数场景（链路短、上下文一致）。
- **多 Agent 收益**：并行取证降 MTTR、按域隔离工具/权限。
- **基线对照**：保留单 Agent 实现，用同一批故障集对比 **成功率 / MTTR / 成本**；无收益则回退单 Agent（《04-Agent 运行时》Graph·多Agent）。

---

## 10. 失败与降级

- 工具失败 → `degraded`，缺失该路证据继续（《04-Agent 运行时》Graph·降级路由）。
- 结构化输出失败 → 兜底链 → 转人工（07 §4）。
- 不收敛（轮次/预算耗尽）→ `escalated`，附已收集证据。

---

## 11. 与其它文档边界

| 本文定义 | 下游/上游 |
| --- | --- |
| 各 Agent 内部逻辑、证据/grounding、记忆策略 | —（本文） |
| 节点/路由/循环/HITL 流程 | 《04-Agent 运行时》 |
| State 字段 / ContextState | 《04-Agent 运行时》 |
| 检索算法 / 评估 | 《10-RAG》 |
| 审批分级与 SLA | 《11-HITL》 |

---

## 12. 参考清单

- Holmes：Evidence-Grounded LLM Agent（可审计调查）。
- PRIME：Verifiable Evidence-Grounded Reasoning / chain-of-verification。
- ReAct 与 Plan-and-Execute(-Replan) 范式对照。
- Single vs Multi-Agent 工程权衡实践。
