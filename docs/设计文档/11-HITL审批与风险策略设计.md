---
title: OpsPilot HITL 审批与风险策略设计
module: HITL 审批与风险策略（Gate/Policy/Sweeper）
doc_id: OPSPILOT-MOD-11
version: v0.1
date: 2026-12-13
owner: zby
status: 草案(内部)
tags: [opspilot/hitl, opspilot/审批, project/aiops]
---

# OpsPilot HITL 审批与风险策略设计

> 覆盖风险分级（L0/L1/L2）、interrupt/resume 审批、approve/edit/reject、编辑重校验、SLA 超时升级、审批 RBAC/审计。图流程见《04-Agent 运行时》Graph·HITL；执行门控见《07》；表见《06》。

## 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
| --- | --- | --- | --- |
| v0.1 | 2026-12-13 | zby | 初稿（按模块设计模板重构） |

## 1 引言

### 1.1 编写目的
面向开发/值班/负责人，定义"高风险动作必须人审"的分级与审批机制，保证故障自愈安全可控、可审计。

### 1.2 项目背景
自动处置一旦误操作代价高；审批是把"自动化"收敛到"可控自动化"的关键闸门（ITIL 变更思想）。

### 1.3 术语与缩略语

| 术语 | 说明 |
| --- | --- |
| HITL | Human-in-the-loop 人工介入 |
| interrupt/resume | 图挂起/恢复 |
| L0/L1/L2 | 风险分级 |
| SLA 升级 | 审批超时自动升级 |

### 1.4 参考资料
- 《04-Agent 运行时》Graph·HITL、条件路由
- 《07-模型与工具层》执行门控；《06》approvals/audit_log
- 生产故障自愈 HITL 高危止血审批；Governance by Construction；ITIL 4 变更管理

## 2 模块概述

### 2.1 功能描述
对处置方案做风险分级；L0 自动执行，L1/L2 挂起等人工 approve/edit/reject；编辑后重校验；SLA 超时升级。

### 2.2 设计目标

| 类别 | 目标 |
| --- | --- |
| 功能 | 完成 FR-6：分级 + 审批 + 编辑重校验 + SLA |
| 性能 | 挂起不阻塞 worker；审批台账实时推送 |
| 质量 | 决策可审计、不可篡改；高风险远必人审 |

### 2.3 设计约束
挂起基于 checkpoint；单租户 MVP；审批通过方可执行但仍受 Guard 约束。

## 3 模块架构

### 3.1 在系统中的位置
见《04》Graph：`gate` 节点（interrupt）+ 独立 `sweeper`（SLA）+ 审批台（API/SSE）。

### 3.2 内部结构

```mermaid
flowchart LR
  PL["Planner"] --> G["Gate(interrupt)"]
  G -->|L0| EX["Execute"]
  G -->|L1/L2| AP["审批台"]
  AP -->|approve/edit/reject| G
  SW["Sweeper"] -->|SLA 到点| G
  AP --> DB[("approvals/audit_log")]
```

### 3.3 依赖关系

| 依赖方 / 被依赖 | 说明 |
| --- | --- |
| checkpoint | 挂起/恢复 |
| sweeper | SLA 调度 |
| Postgres | 审批/审计 |
| 执行器《07》 | 审批通过后执行 |

## 4 功能设计

### 4.1 功能清单

| 功能编号 | 功能名称 | 功能描述 | 优先级 | 对应需求 |
| --- | --- | --- | --- | --- |
| F-01 | 风险分级 | 自动判 L0/L1/L2（可升不可降） | 高 | FR-6 |
| F-02 | 审批挂起/恢复 | interrupt/resume | 高 | FR-6 |
| F-03 | 审批操作 | approve/edit/reject | 高 | FR-6 |
| F-04 | 编辑重校验 | 改方案→schema+重分级→再 gate | 高 | FR-6 |
| F-05 | SLA 升级 | 超时升级/取消 | 中 | FR-6 |
| F-06 | 权限与审计 | RBAC + append-only 审计 | 高 | FR-10 |

### 4.2 业务流程

```mermaid
flowchart TB
  A["plan 生成"] --> B{"risk=L0?"}
  B -- 是 --> X["execute 自动"]
  B -- 否 --> C["interrupt 挂起"]
  C --> D{"人工决策"}
  D -- approve --> X
  D -- edit --> E["重校验+重分级"] --> C
  D -- reject --> F["finalize(rejected)"]
  C -.SLA 超时.-> G["升级/取消"]
```

### 4.3 状态/时序图

```mermaid
sequenceDiagram
  participant G as Gate
  participant P as Postgres
  participant U as 审批台
  participant E as Executor
  G->>P: 保存挂起(state)
  U->>P: 拉取待审
  U->>G: Command(resume=approve/edit/reject)
  alt approve
    G->>E: 执行
  else edit
    G->>G: 重校验+重分级
  else reject
    G->>G: finalize(rejected)
  end
```

## 5 接口设计

> 细节见《接口文档》。

### 5.1 对外接口（清单）

| 接口 | 职责 | 详见 |
| --- | --- | --- |
| 审批列表/详情（REST） | 展示待审 | 《接口文档》 |
| 审批决策（REST）/ SSE | approve/edit/reject + 推送 | 《接口文档》 |

### 5.2 内部接口
`Command(resume=decision)` 恢复图；sweeper → `resume=escalate`。

### 5.3 依赖的外部接口
身份/RBAC 服务（未来）；checkpoint。

## 6 数据设计

### 6.1 涉及数据表

| 表 | 用途 | 详见 |
| --- | --- | --- |
| `approvals` | 审批状态/决策/SLA | 《06》§6.8 |
| `audit_log` | 审批审计（append-only） | 《06》§6.12 |

### 6.2 核心数据结构
`ApprovalDecision{action: approve|edit|reject, edits?, by, ts}`。

### 6.3 数据字典 / 枚举

| 字段/枚举 | 取值 | 说明 |
| --- | --- | --- |
| risk_level | L0 / L1 / L2 | 风险级（可升不可降） |
| approval.status | pending/approved/edited/rejected/escalated/expired | 审批状态 |
| approval.decision | approve/edit/reject | 决策动作（与 status 解耦） |

## 7 详细设计

### 7.1 类/组件职责

| 组件 | 职责 |
| --- | --- |
| Gate | interrupt 挂起与恢复 |
| Policy | 风险分级（可升不降） |
| ApprovalService | 审批操作与重校验 |
| Sweeper | SLA 扫描升级 |

### 7.2 关键函数

| 函数 | 功能 | 输入 | 返回 | 处理逻辑 | 异常 |
| --- | --- | --- | --- | --- | --- |
| `gate` | 挂起/恢复 | state | approval | L0 直放，否则 interrupt | — |
| `classify` | 风险分级 | plan | risk | 规则+覆写(升) | — |
| `apply_edit` | 编辑重校验 | plan,edits | plan | schema+重分级 | 校验失败→打回 |
| `sla_scan` | SLA 扫描 | — | escalations | next_check_at 到点 | — |

### 7.3 核心算法
- **风险分级**：规则映射 action_type/影响面；**只升不降**覆写。
- **编辑重校验**：对编辑后 plan 重新 Pydantic 校验 + 重分级，再回 gate；若重分级升高（L1→L2）须具备更高审批权者二次审批。
- **并发审批 / resume 幂等**：乐观锁（version）——resume 前 `UPDATE approvals SET status=?,version=version+1 WHERE id=? AND status='pending' AND version=?` 抢锁，成功才发 `Command(resume)`；双击/重复 resume 只生效一次，执行侧仍靠幂等键兜底。
- **resume 语义**：LangGraph resume 会使被挂起节点从头重跑，`gate` 在 `interrupt()` 前必须无副作用（详见《04》§3.7）。

## 8 非功能性设计

### 8.1 性能
挂起不占 worker；sweeper 周期扫描。SLA 唯一真相为 DB `approvals.next_check_at`；Redis `approvals:delay` 仅作可重建调度缓存（丢失后由 DB 重建）。
### 8.2 可靠性
SLA 超时必升级/取消，不无限挂起；恢复幂等。单实例 sweeper；多实例用 `SELECT … FOR UPDATE SKIP LOCKED` 抢占 + 幂等 resume。审批挂起期间事故被取消/自愈时，sweeper 以 reject/expire 收尾并 resume 图。
### 8.3 安全
RBAC：谁可批 L1/L2（L1→on-call，L2→TL/owner）。本系统方案由 Planner 自动生成，**无人类"申请人"**，故不设 `requested_by`/SoD 字段，审批约束由 RBAC + 决策记录 + L2 再认证保证；若后续引入"人工发起/改单再提交"路径，再要求发起人≠审批人。L2 须再认证（失败即拒绝），break-glass 走审计+事后复核。审计 append-only（MVP：DB 角色无 UPDATE/DELETE + 触发器拒改；哈希链/WORM 列未来）。
### 8.4 日志
记录决策人、动作、编辑 diff、时间、trace_id。

## 9 异常处理设计

| 异常场景 | 触发条件 | 处理策略 | 错误码 |
| --- | --- | --- | --- |
| reject | 人工拒绝 | finalize(rejected) + 审计 | INFO_REJECT |
| 编辑校验失败 | schema/分级失败 | 打回审批台 | ERR_EDIT |
| SLA 超时 | 到点未决 | 升级/取消 | WARN_SLA |
| 并发冲突 | 版本落后 | 要求刷新 | ERR_CONFLICT |

## 10 部署与配置
sweeper 扫描周期、SLA 阈值（按风险级）、审批角色映射。

## 11 测试要点
- 分级：L0 直执行、L1/L2 挂起。
- 编辑：重校验/重分级生效。
- SLA：超时升级/取消。
- 并发：乐观锁生效。
- 审计：决策不可篡改可追溯。

## 12 附录
- **审批角色矩阵**：L1→on-call；L2→TL/owner。edit 导致重分级升高时按更高风险级要求审批人。
- **SLA 策略**：L1 超时→升级至 L2 审批人；L2 超时→escalate/expire。
- **已知边界**：人工发起路径下的 SoD、独立权限服务、多实例 sweeper 抢占、哈希链审计为后续增强；MVP 以单实例 + DB 约束 + RBAC/L2 再认证实现。
