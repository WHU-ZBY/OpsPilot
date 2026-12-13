---
title: OpsPilot HITL 审批与风险策略设计
version: v0.1
status: 草案（待评审）
date: 2026-12-13
tags:
  - opspilot/hitl
  - opspilot/审批
  - project/aiops
---

# OpsPilot HITL 审批与风险策略设计

> [!abstract] 边界
> 覆盖**风险分级（L0/L1/L2）+ interrupt/resume 审批 + approve/edit/reject + 编辑重校验 + SLA 超时升级 + 审批 RBAC/审计**。
> 流程/路由见《04-Agent 运行时》Graph（HITL、条件路由）；工具执行门控见《07》；审批/审计表见《06》。

---

## 1. 设计原则

1. **风险分级门控**：低风险自动化、高风险必人审（ITIL 变更思想）。
2. **人审一等公民**：审批是**持久化挂起**（checkpoint + interrupt），不是阻塞线程。
3. **最小必要批准**：批的是"具体方案"，不是"一次性授权未来所有动作"。
4. **编辑后重校验**：人改方案 → 重新 schema 校验 + 风险重分级，再执行。
5. **可审计**：决策、审批人、编辑内容全留痕。

---

## 2. 参考与对标

| 参考 | 借鉴点 |
| --- | --- |
| 生产故障自愈的 **Human-in-the-Loop：高危止血动作交互式审批** | 高危动作强制人工、交互式审批 |
| **Governance by Construction**（策略在结构检查点拦截：Intent Guard、审批门） | 在流程"检查点"处强制策略，而非靠 prompt |
| **ITIL 变更管理**（按风险/影响分级审批） | L0/L1/L2 风险分级与审批路径 |

---

## 3. 风险分级

| 级别 | 含义 | 示例 | 审批 |
| --- | --- | --- | --- |
| **L0** | 只读/无副作用 | 查询、诊断、报表 | 自动执行 |
| **L1** | 可逆、低风险动作 | 重启单实例、扩容、清缓存 | 人工审批（可并行 approve） |
| **L2** | 高危/影响面大 | 回滚、配置变更、批量操作 | 强制人工审批 + dry-run + 双人/更高权限（可按需） |

- 分级由 Planner + Policy 依据 `action_type/影响面/历史` 自动判定；**程序侧可覆写为更高级别**（只能升，不能降）。

---

## 4. 审批流程（interrupt / resume）

```text
plan → gate:
  L0            → 直接 execute
  L1/L2         → interrupt(展示 plan + 证据 + 风险级) 挂起，state 落 checkpoint
审批台: approve / edit / reject
  approve       → Command(resume=approve) → execute
  edit          → 人改方案 → 重新校验(schema+风险重分级) → 再次 gate（可再 approve）
  reject        → finalize(rejected) + 审计
```

- **挂起不阻塞**：worker 释放；恢复从挂起点继续（已完成节点不重跑）。
- **决策记录**：`approvals` 表写决策人、时间、编辑 diff（06 §5.1）。

---

## 5. 审批台与 SSE

- 展示：方案、风险级、证据链引用、dry-run 结果（若有）。
- 操作：approve / edit / reject；编辑后前端提示"将重新校验风险"。
- 交互：FastAPI 端点触发 `Command(resume=…)`；SSE 推送审批状态与推理过程（《04-Agent 运行时》Graph·HITL）。

---

## 6. SLA 超时升级

- `approvals.sla_deadline` + `next_check_at`；独立 `sweeper` 扫描到点（06 §6 ZSET）。
- 到点策略：**升级**（更高权限/值班负责人）或 **超时自动取消**（按风险级配置）。
- 升级与取消均写审计；绝不无限挂起。

---

## 7. 权限与审计

- **RBAC**：谁能批 L1、谁能批 L2（角色/值班）；编辑权限与批准权限可分离。
- **审计**：审批主体、动作、参数摘要、编辑差异、时间、trace_id 全落 `audit_log`（append-only，06 §5）。
- **不可篡改**：审计表只追加，不允许 update/delete。

---

## 8. 与执行衔接

- approve 后交 `Executor`（07 §6）：再走**白名单校验 + dry-run（L2）+ 幂等键**后执行。
- 审批"批准"≠跳过执行门控：意图批准后仍受程序侧 Guard 约束。

---

## 9. 失败与边界

| 情况 | 处理 |
| --- | --- |
| reject | `finalize(rejected)`，保留证据与审计 |
| edit 后校验失败 | 打回审批台，提示原因 |
| SLA 超时 | 升级 / 取消（按策略） |
| 并发审批冲突 | 乐观锁（版本号），后到者需刷新 |

---

## 10. 与其它文档边界

| 本文定义 | 下游/上游 |
| --- | --- |
| 风险分级、审批流、SLA、RBAC/审计 | —（本文） |
| 图节点/路由/HITL 机制 | 《04-Agent 运行时》 |
| 执行门控/沙箱/幂等 | 《07-模型与工具层》 |
| approvals / audit_log 表 | 《06-数据与存储》 |

---

## 11. 参考清单

- 生产故障自愈 HITL：高危止血动作交互式审批机制。
- Governance by Construction：策略在结构检查点（Intent Guard / 审批门）强制。
- ITIL 4 变更管理：基于风险/影响的变更审批。
