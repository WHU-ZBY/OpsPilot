---
title: OpsPilot Agent 层设计
module: Agent 层（调查子 Agent + 诊断 + 规划 + 上下文 + 记忆）
doc_id: OPSPILOT-MOD-09
version: v0.2
date: 2026-12-13
owner: zby
status: 草案(内部)
tags: [opspilot/agent, project/aiops]
---

# OpsPilot Agent 层设计

> 覆盖调查子 Agent（logs/metrics）、诊断 Agent、规划 Agent、上下文管理与记忆策略。图节点/路由/HITL 流程见《04-Agent 运行时》；State 见《04》；RAG 见《10》；审批见《11》。

## 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
| --- | --- | --- | --- |
| v0.1 | 2026-12-13 | zby | 初稿（按模块设计模板重构） |
| v0.2 | 2026-12-13 | zby | 4.2 明确子 Agent 出口为「本路证据足够/步数·预算尽」，补两层充分性判据 |

## 1 引言

### 1.1 编写目的
面向开发/测试，定义各 Agent 内部推理逻辑：取证、诊断、规划、上下文压缩与记忆。

### 1.2 项目背景
Agent 层是系统"能力面"，决定根因质量与处置方案质量；控制面（状态机/调度）见《04》。

### 1.3 术语与缩略语

| 术语 | 说明 |
| --- | --- |
| ReAct | 观察→决策→行动→写回循环 |
| grounding | 结论绑定可验证证据 |
| Evidence | 带来源引用的证据 |
| Plan-Execute-Replan | 规划-执行-重规划 |

### 1.4 参考资料
- 《04-Agent 运行时》（State、节点、循环）
- 《10-RAG》《11-HITL》《07-模型与工具层》
- Holmes（evidence-grounded 可审计调查）、PRIME（可验证证据推理）、ReAct / Plan-and-Execute 范式

## 2 模块概述

### 2.1 功能描述
子 Agent 并行取证产出证据；诊断融合排序并判定置信度；规划生成分级方案；上下文压缩与记忆沉淀。

### 2.2 设计目标

| 类别 | 目标 |
| --- | --- |
| 功能 | 完成 FR-3/4/5/9/13 的 Agent 侧能力 |
| 性能 | 并行取证降低调查时长；有界循环控成本 |
| 质量 | 结论有证据引用；单 Agent 基线对照证明多 Agent 收益 |

### 2.3 设计约束
调查用 ReAct；处置走 Plan-Execute-Replan；单租户 MVP。

## 3 模块架构

### 3.1 在系统中的位置
见《03》C4 与《04》Graph：dispatcher 调度子 Agent，本层描述各 Agent 内部实现。

### 3.2 内部结构

```mermaid
flowchart LR
  ORC["Coordinator"] --> INV["Investigator<br/>logs/metrics"]
  INV --> DG["Diagnoser<br/>融合/置信度/重规划"]
  DG --> PL["Planner<br/>RAG+方案+分级"]
  INV --> CTX["Context Manager"]
  DG --> CTX
  PL --> CTX
  DG --> MEM["Memory 策略"]
```

### 3.3 依赖关系

| 依赖方 / 被依赖 | 说明 |
| --- | --- |
| 工具层《07》 | 取证/检索工具 |
| 检索《10》 | Playbook 证据 |
| State《04》 | 证据/计划/上下文 |
| 模型网关 | 推理 |

## 4 功能设计

### 4.1 功能清单

| 功能编号 | 功能名称 | 功能描述 | 优先级 | 对应需求 |
| --- | --- | --- | --- | --- |
| F-01 | 并行取证 | 子 Agent ReAct 取证产出 Evidence | 高 | FR-3 |
| F-02 | 证据融合与置信度 | 假设排序、置信度判定 | 高 | FR-4 |
| F-03 | 动态重规划 | 触发条件 + 版本 + 留痕 | 中 | FR-4 |
| F-04 | 方案生成与分级 | RAG 取据→ActionPlan + L0/L1/L2 | 高 | FR-5 |
| F-05 | 上下文压缩 | 结构化保留 + 原文回查 | 高 | FR-13 |
| F-06 | 分层记忆 | 短期状态/长期案例写入受控 | 中 | FR-9 |

### 4.2 业务流程（调查子 Agent ReAct）

```mermaid
flowchart TB
  A["构造/改写查询"] --> B["调只读工具"]
  B --> C["观察结果"]
  C --> D["提取 Evidence（去重）"]
  D --> E{"本路证据足够?"}
  E -- 是 --> F["输出 Evidence[]"]
  E -- 否 --> G{"步数/预算尽?"}
  G -- 否 --> A
  G -- 是 --> H["输出部分 Evidence（标注未充分）"]
```

**两层"充分性"判断**，不要混为一谈：

| 层级 | 判断者 | 判据 | 出口 |
| --- | --- | --- | --- |
| 本路证据是否足够 | 子 Agent（本图） | ① 覆盖子问题关键维度（时间窗/影响面/错误签名/变更）；② 边际收益≈0（连续若干次查询去重后无新增 Evidence） | 足够→输出；不足且步数/预算未尽→继续；尽→输出部分+标注 |
| 整体是否调查充分 | Diagnoser（04 §3.6） | 整体 `confidence≥阈值`、无关键证据缺口、`rounds<3` 且总预算足 | 充分→出方案；不足→再发一轮取证；闸尽→escalated 附证据 |

- **本路足够**是"早停"信号，避免为耗尽预算而空转；预算/步数只是兜底，不是唯一依据。
- **步数上限**（`max_steps`）与单路预算（如 8000 token）同为硬闸，防止工具循环发散。
- "调查充分"（是否再来一轮）由 Diagnoser 基于**汇合后**的证据集判定，子 Agent 不掌握全局。

### 4.3 时序图（诊断→规划）

```mermaid
sequenceDiagram
  participant D as Diagnoser
  participant P as Planner
  participant R as Retriever
  participant M as Model
  D->>M: 融合证据/排序
  M-->>D: 根因 + confidence(引用校验)
  D->>P: root_cause + evidence
  P->>R: 检索 Playbook
  R-->>P: ranked docs
  P->>M: 生成 ActionPlan + 分级
```

## 5 接口设计

> 细节见《接口文档》。

### 5.1 对外接口（清单）

| 接口 | 职责 | 详见 |
| --- | --- | --- |
| investigate(incident, source, budget) | 取证 | 内部/图节点 |
| diagnose / plan | 诊断/规划 | 内部/图节点 |

### 5.2 内部接口
子 Agent ↔ Coordinator：Send 输入输出契约（见《04》§2.8）。

### 5.3 依赖的外部接口
只读工具（Prometheus/Loki/…）、Retriever。

## 6 数据设计

### 6.1 涉及数据表

| 表 | 用途 | 详见 |
| --- | --- | --- |
| `evidence`/`hypotheses`/`plans` | 证据/假设/方案 | 《06》§6.4–6.6 |
| `memory` | 长期记忆 | 《06》§6.11 |

### 6.2 核心数据结构
`Evidence` / `ContextState`（见《04》§2.5）；`ActionPlan`（结构化）。

### 6.3 数据字典 / 枚举

| 字段/枚举 | 取值 | 说明 |
| --- | --- | --- |
| agent | logs / metrics / dispatcher | 证据来源 |
| confidence | 0~1 | 根因置信度 |
| plan_version | 单调递增 | 重规划版本 |

## 7 详细设计

### 7.1 类/组件职责

| 组件 | 职责 |
| --- | --- |
| Investigator | 子 Agent 取证循环 |
| Diagnoser | 融合/排序/置信度/重规划 |
| Planner | RAG 取据 + 方案 + 分级 |
| ContextManager | 压缩与保留 |
| MemoryPolicy | 写入/检索/删除策略 |

### 7.2 关键函数

| 函数 | 功能 | 输入 | 返回 | 处理逻辑 | 异常 |
| --- | --- | --- | --- | --- | --- |
| `investigate` | 取证 | incident,source,budget | Evidence[] | ReAct 循环 | 超时→空+degraded |
| `diagnose` | 融合 | evidence | root_cause,confidence | 排序+grounding 校验 | 低置信→补充/转人工 |
| `replan` | 重规划 | state | plan_version+1 | 触发条件+留痕 | 用尽→escalate |
| `plan` | 方案 | root_cause,docs | ActionPlan,risk | 生成+分级 | 解析失败→转人工 |
| `compact` | 压缩 | state | ContextState | 结构化保留+回查 | 校验失败→回读 |

### 7.3 核心算法
- **grounding 校验**：结论引用的 `evidence_id` 必须在证据集合中存在，否则拒绝。
- **有界补充**：confidence<阈值 且 rounds<3 且预算足才回 Coordinator，否则转人工。

## 8 非功能性设计

### 8.1 性能
子 Agent 并行取证；上下文压缩降低 token。
### 8.2 可靠性
单路取证失败→degraded 不阻断；不收敛→escalate 附证据。
### 8.3 安全
结论必须引用证据；不可信输入隔离（见《12》）。
### 8.4 日志
记录每轮决策、证据引用、置信度、压缩事件。

## 9 异常处理设计

| 异常场景 | 触发条件 | 处理策略 | 错误码 |
| --- | --- | --- | --- |
| 取证超时 | 工具/预算 | 空证据+degraded 继续 | ERR_INVEST |
| 证据不足 | confidence<阈值 | 有界补充→否则转人工 | WARN_LOWCONF |
| 引用缺失 | 引用不存在的 evidence_id | 拒绝该结论 | ERR_GROUNDING |
| 方案解析失败 | 结构化失败 | 兜底链→转人工 | ERR_PLAN |

## 10 部署与配置
依赖工具层与检索服务；预算/阈值（confidence、rounds、max token、max_steps）可配置。

## 11 测试要点
- 取证：两路并行合并去重、单路失败降级。
- 诊断：引用校验拒绝幻觉；低置信触发补充调查。
- 重规划：触发去重、版本递增、留痕。
- 压缩：关键约束不丢、原文可回查。
- 基线：单 Agent vs 多 Agent 成功率/MTTR/成本对比。

## 12 附录
（评测样本、阈值调参记录）
