---
title: OpsPilot 控制台 REST API
module: 接口 / REST
doc_id: OPSPILOT-API-01
version: v0.2
date: 2026-12-13
owner: zby
status: 草案(内部)
tags: [opspilot/api, opspilot/rest, project/aiops]
---

# OpsPilot 控制台 REST API

> 面向 Web 控制台（《13》）与外部查询的 REST 接口。每个端点按《00》§12 模板描述（名称 / 路径 / 描述 / 权限 / 参数 / 请求体 / 响应体 / 示例 / 错误）；字段类型采用 OpenAPI 风格记号；通用对象见《00》§7.2。所有路径前缀 `/api/v1`。

## 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
| --- | --- | --- | --- |
| v0.1 | 2026-12-13 | zby | 初稿 |
| v0.2 | 2026-12-13 | zby | 按统一模板重排：端点信息表 + 请求/响应字段类型 + 示例 |

## 1 端点索引

| 方法 | 路径 | 名称 | 角色 |
| --- | --- | --- | --- |
| POST | `/auth/login` | 登录 | 公开 |
| POST | `/auth/reauth` | L2 再认证 | approver/admin |
| GET | `/me` | 当前用户 | 已登录 |
| GET | `/alerts` | 告警列表 | viewer+ |
| GET | `/alerts/{id}` | 告警详情 | viewer+ |
| POST | `/alerts/{id}/silence` | 静默告警 | on_call+ |
| POST | `/alerts/{id}/merge` | 并入事故 | on_call+ |
| GET | `/incidents` | 事故列表 | viewer+ |
| GET | `/incidents/{id}` | 事故详情 | viewer+ |
| GET | `/incidents/{id}/evidence` | 证据链 | viewer+ |
| GET | `/incidents/{id}/hypotheses` | 根因假设 | viewer+ |
| GET | `/incidents/{id}/plans` | 方案 | viewer+ |
| GET | `/incidents/{id}/executions` | 执行记录 | viewer+ |
| GET | `/incidents/{id}/timeline` | 决策时间线 | viewer+ |
| POST | `/incidents/{id}/actions` | 事故操作 | on_call+ |
| GET | `/approvals` | 审批队列 | viewer+ |
| GET | `/approvals/{id}` | 审批详情 | viewer+ |
| POST | `/approvals/{id}/decision` | 审批决策 | approver+ |
| GET | `/stats` | 统计聚合 | viewer+ |
| GET | `/stats/export` | 统计导出 | viewer+ |
| GET | `/audit` | 审计查询 | viewer+ |
| GET | `/health` | 健康 | 公开 |
| GET | `/ready` | 就绪 | 公开 |
| GET | `/metrics` | Prometheus 指标导出（根路径） | 公开 |
| GET | `/traces/{trace_id}` | Trace 查询（含失败分层） | viewer+ |

## 2 通用约定引用
- 鉴权/RBAC/再认证：§3；分页/过滤/排序：《00》§5；幂等/乐观锁：《00》§6；错误码：《00》§4；枚举与共享 Schema：《00》§7；类型记号：《00》§12。
- 列表响应统一为 `ListPage<T>`（`items`/`next_cursor`/`total?`，见《00》§7.3）。

## 3 认证

### 3.1 登录

| 项 | 值 |
| --- | --- |
| 名称 | 登录 |
| 方法 / 路径 | `POST /api/v1/auth/login` |
| 描述 | 用户名密码换取 Bearer Token |
| 权限 | 公开 |
| 幂等 | 否 |

**请求体**（`application/json`）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| username | string | 是 | 用户名 |
| password | string | 是 | 密码（不落日志） |

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| token | string | 是 | JWT（Bearer） |
| expires_at | date-time | 是 | 过期时间 |
| user | object | 是 | `{id:string, name:string, roles:enum[]}` |

**示例**

请求：
```json
{ "username": "sre", "password": "***" }
```
响应 `200`：
```json
{ "token": "<JWT>", "expires_at": "2026-12-13T09:00:00Z",
  "user": {"id": "u-1", "name": "sre", "roles": ["on_call", "approver"]} }
```

**错误**：`401 ERR_AUTH`；`429 ERR_RATE_LIMIT`

### 3.2 L2 再认证

| 项 | 值 |
| --- | --- |
| 名称 | L2 再认证 |
| 方法 / 路径 | `POST /api/v1/auth/reauth` |
| 描述 | 为 L2 审批获取短期再认证令牌 |
| 权限 | approver / admin |
| 幂等 | 否 |

**请求体**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| password | string | 是 | 二次认证凭据 |

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| reauth_token | string | 是 | 短期令牌（5 分钟） |
| expires_at | date-time | 是 | 过期时间 |
| scope | enum(`L2`) | 是 | 用途范围 |

**示例**：请求 `{"password":"***"}`；响应 `{"reauth_token":"<t>","expires_at":"...","scope":"L2"}`

**错误**：`401 ERR_AUTH`；`403 ERR_FORBIDDEN`

### 3.3 当前用户

| 项 | 值 |
| --- | --- |
| 名称 | 当前用户 |
| 方法 / 路径 | `GET /api/v1/me` |
| 描述 | 返回当前登录用户与角色 |
| 权限 | 已登录 |
| 幂等 | 是（GET） |

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| id | string | 是 | 用户 ID |
| name | string | 是 | 用户名 |
| roles | enum[] | 是 | viewer/on_call/approver/admin |

**示例**：`{"id":"u-1","name":"sre","roles":["on_call"]}`

**错误**：`401 ERR_AUTH`

## 4 告警

### 4.1 告警列表

| 项 | 值 |
| --- | --- |
| 名称 | 告警列表 |
| 方法 / 路径 | `GET /api/v1/alerts` |
| 描述 | 按条件分页查询；支持去重聚合与原始视图 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |
| 实时 | `alert.created` |

**Query 参数**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| view | enum(`dedup`,`raw`) | 否 | `dedup` | 去重视图 / 原始视图 |
| service | string[] | 否 | — | 逗号分隔 |
| severity | enum[] | 否 | — | critical/warning/info |
| status | enum[] | 否 | — | firing/resolved/suppressed |
| label | string[] | 否 | — | `key:value` |
| from / to | date-time | 否 | now-24h / now | 时间窗（按 last_seen） |
| q | string | 否 | — | 关键字 |
| limit / cursor / order | integer / string / enum(`asc`,`desc`) | 否 | 50 / — / desc | 见《00》§5 |

**请求体**：无

**响应体** `200` → `ListPage<Alert>`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| items | array<Alert> | 是 | Alert 见《00》§7.2；`view=dedup` 含 count/first_seen/last_seen |
| next_cursor | string? | 是 | null 表示无更多 |
| total | integer? | 否 | 可省略 |

**示例**

请求：`GET /api/v1/alerts?view=dedup&service=svc-a&severity=critical&limit=50`

响应 `200`：
```json
{ "items": [
  { "id": 10241, "fingerprint": "svc-a|mem|pod-7f9", "service": "svc-a",
    "metric": "container_memory_usage", "severity": "critical",
    "labels": {"pod": "svc-a-7f9"}, "status": "firing",
    "first_seen": "2026-12-13T07:50:00Z", "last_seen": "2026-12-13T08:02:00Z",
    "count": 12, "raw_ref": "blob://alerts/10241" }
], "next_cursor": null, "total": 1 }
```

**错误**：`400 ERR_INVALID`；`401 ERR_AUTH`；`403 ERR_FORBIDDEN`；`429 ERR_RATE_LIMIT`

### 4.2 告警详情

| 项 | 值 |
| --- | --- |
| 名称 | 告警详情 |
| 方法 / 路径 | `GET /api/v1/alerts/{id}` |
| 描述 | 返回告警及去重/抑制/关联事故信息 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`id`（integer，必填，告警主键）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| alert | Alert | 是 | 见《00》§7.2 |
| dedup | object | 是 | `{fingerprint:string, merged_alerts:integer}` |
| suppression | object? | 是 | `{suppressed_by:string, until:date-time}` 或被静默时为 null |
| related_incident | object? | 是 | `{incident_id:UUID, status:string}` |
| raw_ref | string? | 是 | 原文指针 |

**示例**

响应 `200`：
```json
{ "alert": {"id": 10241, "...": "Alert"},
  "dedup": {"fingerprint": "svc-a|mem|pod-7f9", "merged_alerts": 12},
  "suppression": {"suppressed_by": "rule-mem-noise", "until": "2026-12-13T10:00:00Z"},
  "related_incident": {"incident_id": "0b6c-...-e1", "status": "awaiting_approval"},
  "raw_ref": "blob://alerts/10241" }
```

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 4.3 静默告警

| 项 | 值 |
| --- | --- |
| 名称 | 静默告警 |
| 方法 / 路径 | `POST /api/v1/alerts/{id}/silence` |
| 描述 | 在时间窗内抑制该告警（写审计） |
| 权限 | on_call+ |
| 幂等 | 建议带 `Idempotency-Key` |

**Path 参数**：`id`（integer，必填）

**请求体**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| until | date-time | 是 | 静默截止 |
| reason | string | 是 | 原因（写审计） |

**响应**：`204` 无内容

**示例**：请求 `{"until":"2026-12-13T12:00:00Z","reason":"已知维护"}`

**错误**：`400 ERR_INVALID`；`403 ERR_FORBIDDEN`；`404 ERR_NOT_FOUND`

### 4.4 并入事故

| 项 | 值 |
| --- | --- |
| 名称 | 告警并入事故 |
| 方法 / 路径 | `POST /api/v1/alerts/{id}/merge` |
| 描述 | 将告警关联到指定事故 |
| 权限 | on_call+ |
| 幂等 | 是（同一 incident 重复并入无副作用） |

**Path 参数**：`id`（integer，必填）

**请求体**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| incident_id | UUID | 是 | 目标事故 |

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| alert_id | integer | 是 | 告警 ID |
| incident_id | UUID | 是 | 事故 ID |

**示例**：请求 `{"incident_id":"0b6c-...-e1"}`；响应 `{"alert_id":10241,"incident_id":"0b6c-...-e1"}`

**错误**：`403 ERR_FORBIDDEN`；`404 ERR_NOT_FOUND`；`409 ERR_CONFLICT`（事故终态）

## 5 事故

### 5.1 事故列表

| 项 | 值 |
| --- | --- |
| 名称 | 事故列表 |
| 方法 / 路径 | `GET /api/v1/incidents` |
| 描述 | 按状态/风险/服务等分页查询事故 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |
| 实时 | `incident.updated` |

**Query 参数**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| status | enum[] | 否 | — | triage/investigating/diagnosed/awaiting_approval/executing/verifying/done/escalated/failed |
| risk_level | enum[] | 否 | — | L0/L1/L2 |
| severity | enum[] | 否 | — | critical/warning/info |
| service | string[] | 否 | — | 逗号分隔 |
| from / to | date-time | 否 | — | 按 updated_at |
| q | string | 否 | — | 关键字 |
| limit / cursor / order | — | 否 | 50 / — / desc | 见《00》§5 |

**请求体**：无
**响应体** `200` → `ListPage<Incident>`（Incident 见《00》§7.2）

**示例**

响应 `200`：
```json
{ "items": [
  { "incident_id": "0b6c-...-e1", "title": "svc-a 内存泄漏", "status": "awaiting_approval",
    "risk_level": "L1", "severity": "critical", "root_cause_id": "h-2f1a",
    "thread_id": "0b6c-...-e1", "created_at": "2026-12-13T07:50:05Z",
    "updated_at": "2026-12-13T08:03:10Z" }
], "next_cursor": null }
```

**错误**：`400 ERR_INVALID`；`401 ERR_AUTH`；`403 ERR_FORBIDDEN`

### 5.2 事故详情

| 项 | 值 |
| --- | --- |
| 名称 | 事故详情 |
| 方法 / 路径 | `GET /api/v1/incidents/{id}` |
| 描述 | 返回事故核心信息、进度、根因、方案与审批摘要 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |
| 实时 | `incident.updated` |

**Path 参数**：`id`（UUID，必填）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| incident | Incident | 是 | 见《00》§7.2 |
| summary | object | 是 | `{rounds:integer, evidence_count:integer, token_spent:integer, confidence:number}` |
| state | object | 是 | `{status:string, risk_level:string, progress:array<string>}` |
| root_cause | Hypothesis? | 是 | 见《00》§7.2 |
| plan | Plan? | 是 | 见《00》§7.2 |
| approval | Approval? | 是 | 见《00》§7.2 |

**示例**

响应 `200`：
```json
{ "incident": {"incident_id": "0b6c-...-e1", "...": "Incident"},
  "summary": {"rounds": 1, "evidence_count": 7, "token_spent": 18230, "confidence": 0.82},
  "state": {"status": "awaiting_approval", "risk_level": "L1",
            "progress": ["triage","investigating","diagnosed","awaiting_approval"]},
  "root_cause": {"id": "h-2f1a", "...": "Hypothesis"},
  "plan": {"id": "p-55d2", "...": "Plan"},
  "approval": {"id": "ap-31c0", "...": "Approval"} }
```

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 5.3 证据链

| 项 | 值 |
| --- | --- |
| 名称 | 证据链 |
| 方法 / 路径 | `GET /api/v1/incidents/{id}/evidence` |
| 描述 | 分页返回事故的证据 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`id`（UUID，必填）
**Query 参数**：`source_type`（enum[]，否）、`agent`（enum[]，否）、`limit`/`cursor`/`order`（见《00》§5）

**响应体** `200` → `ListPage<Evidence>`（Evidence 见《00》§7.2）

**示例**：`{ "items": [ {"evidence_id":"ev-9f3a","incident_id":"0b6c-...-e1","source_type":"log","source_ref":"loki://...","snippet":"OutOfMemoryError...","ts":"2026-12-13T07:55:12Z","confidence":0.82,"agent":"logs"} ], "next_cursor": null }`

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 5.4 根因假设

| 项 | 值 |
| --- | --- |
| 名称 | 根因假设 |
| 方法 / 路径 | `GET /api/v1/incidents/{id}/hypotheses` |
| 描述 | 返回假设列表与选中根因 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`id`（UUID，必填）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| items | array<Hypothesis> | 是 | 见《00》§7.2 |
| selected_id | UUID? | 是 | 选中根因 id |

**示例**：`{ "items": [Hypothesis], "selected_id": "h-2f1a" }`

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 5.5 方案

| 项 | 值 |
| --- | --- |
| 名称 | 事故方案 |
| 方法 / 路径 | `GET /api/v1/incidents/{id}/plans` |
| 描述 | 返回方案版本列表与当前方案 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`id`（UUID，必填）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| items | array<Plan> | 是 | 按 plan_version desc |
| current | UUID? | 是 | 当前方案 id |

**示例**：`{ "items": [Plan], "current": "p-55d2" }`

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 5.6 执行记录

| 项 | 值 |
| --- | --- |
| 名称 | 执行记录 |
| 方法 / 路径 | `GET /api/v1/incidents/{id}/executions` |
| 描述 | 分页返回执行记录 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`id`（UUID，必填）
**Query 参数**：`limit`/`cursor`/`order`（见《00》§5）
**响应体** `200` → `ListPage<ActionExecution>`（见《00》§7.2）

**示例**：`{ "items": [ActionExecution], "next_cursor": null }`

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 5.7 决策时间线

| 项 | 值 |
| --- | --- |
| 名称 | 决策时间线 |
| 方法 / 路径 | `GET /api/v1/incidents/{id}/timeline` |
| 描述 | 返回决策与人工干预时间线（来自审计） |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`id`（UUID，必填）
**Query 参数**：`limit`/`cursor`（见《00》§5）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| items | array<object> | 是 | 每项 `{ts:date-time, type:string, actor:string, summary:string}` |
| next_cursor | string? | 是 | 分页游标 |

**示例**

```json
{ "items": [
  {"ts": "2026-12-13T07:58:00Z", "type": "diagnose", "actor": "system", "summary": "根因: svc-a 内存泄漏"},
  {"ts": "2026-12-13T08:03:10Z", "type": "approved", "actor": "u-1", "summary": "approve"}
], "next_cursor": null }
```

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 5.8 事故操作

| 项 | 值 |
| --- | --- |
| 名称 | 事故操作 |
| 方法 / 路径 | `POST /api/v1/incidents/{id}/actions` |
| 描述 | 重规划 / 取消 / 升级转人工 |
| 权限 | on_call+ |
| 幂等 | 需 `Idempotency-Key` |

**Path 参数**：`id`（UUID，必填）
**Header**：`Idempotency-Key`（string，建议必填）

**请求体**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| action | enum(`replan`,`cancel`,`escalate`) | 是 | 操作类型 |
| reason | string | 否 | 原因（写审计） |

**响应体** `200` / `202`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| incident_id | UUID | 是 | 事故 ID |
| accepted | boolean | 是 | 是否受理 |
| event_id | string | 是 | 关联事件 id（SSE/审计） |

**行为**：`replan`→`202` 异步；`cancel`→状态 `done`(cancelled)；`escalate`→状态 `escalated`

**示例**：请求 `{"action":"replan","reason":"出现新的错误特征"}`；响应 `{"incident_id":"0b6c-...-e1","accepted":true,"event_id":"evt-3a"}`

**错误**：`400 ERR_INVALID`；`403 ERR_FORBIDDEN`；`404 ERR_NOT_FOUND`；`409 ERR_CONFLICT`（状态不允许）

## 6 审批

### 6.1 审批队列

| 项 | 值 |
| --- | --- |
| 名称 | 审批队列 |
| 方法 / 路径 | `GET /api/v1/approvals` |
| 描述 | 待审批/历史队列，默认按 SLA 截止升序 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |
| 实时 | `approval.created`、`approval.updated` |

**Query 参数**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| status | enum[] | 否 | pending | pending/approved/edited/rejected/escalated/expired |
| risk_level | enum[] | 否 | — | L1/L2 |
| incident_id | UUID | 否 | — | 按事故过滤 |
| limit / cursor / order | — | 否 | 50 / — / sla_deadline asc | 见《00》§5 |

**响应体** `200` → `ListPage<ApprovalView>`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| items | array<object> | 是 | `Approval` + `{incident_title:string, action_id:string, sla_remaining_seconds:integer}` |
| next_cursor | string? | 是 | 分页游标 |

**示例**：`{ "items": [ {"id":"ap-31c0","status":"pending","risk_level":"L1","sla_deadline":"2026-12-13T08:30:00Z","sla_remaining_seconds":1200,"incident_title":"svc-a 内存泄漏","action_id":"restart_service"} ], "next_cursor": null }`

**错误**：`400 ERR_INVALID`；`401 ERR_AUTH`；`403 ERR_FORBIDDEN`

### 6.2 审批详情

| 项 | 值 |
| --- | --- |
| 名称 | 审批详情 |
| 方法 / 路径 | `GET /api/v1/approvals/{id}` |
| 描述 | 审批上下文：证据、根因、方案、dry-run、SLA |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`id`（UUID，必填）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| approval | Approval | 是 | 见《00》§7.2（含 version） |
| incident | Incident | 是 | 见《00》§7.2 |
| root_cause | Hypothesis? | 是 | 见《00》§7.2 |
| plan | Plan | 是 | 见《00》§7.2 |
| evidence | array<Evidence> | 是 | 见《00》§7.2 |
| dry_run | object | 是 | `{ok:boolean, impact:string}` |
| sla_remaining_seconds | integer | 是 | 剩余秒 |
| can_decide | boolean | 是 | 当前用户是否可决策 |
| requires_reauth | boolean | 是 | 是否需 L2 再认证 |

**示例**

```json
{ "approval": {"id": "ap-31c0", "status": "pending", "version": 0, "...": "Approval"},
  "incident": {"...": "Incident"}, "root_cause": {"...": "Hypothesis"}, "plan": {"...": "Plan"},
  "evidence": [ {"...": "Evidence"} ],
  "dry_run": {"ok": true, "impact": "restart 1 pod in prod"},
  "sla_remaining_seconds": 1200, "can_decide": true, "requires_reauth": true }
```

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 6.3 审批决策

| 项 | 值 |
| --- | --- |
| 名称 | 审批决策 |
| 方法 / 路径 | `POST /api/v1/approvals/{id}/decision` |
| 描述 | approve / edit / reject，触发执行或收尾 |
| 权限 | approver+ |
| 幂等 | 需 `Idempotency-Key`；乐观锁 `expected_version` |

**Path 参数**：`id`（UUID，必填）
**Header**：`Idempotency-Key`（string，必填）、`X-Reauth-Token`（string，L2 必填）

**请求体**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| decision | enum(`approve`,`edit`,`reject`) | 是 | 决策 |
| reason | string | 是 | 理由（写审计） |
| expected_version | integer | 是 | 乐观锁版本（见审批详情 `approval.version`） |
| edits | object? | 条件 | `decision=edit` 时必填，结构化参数补丁 |

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| approval | Approval | 是 | 更新后的审批 |
| incident_status | enum(...) | 是 | 事故新状态 |
| resumed | boolean | 是 | 是否已 resume 图 |

**行为**：approve→执行（resume）；edit→重校验+重分级（升为 L2 时可能返回 `202` 新 pending）；reject→事故 `done`(rejected)

**示例**

请求：
```json
{ "decision": "approve", "reason": "符合预期", "expected_version": 0, "edits": null }
```
响应 `200`：
```json
{ "approval": {"id": "ap-31c0", "status": "approved", "decision": "approve", "decided_by": "u-1"},
  "incident_status": "executing", "resumed": true }
```

**错误**：`400 ERR_INVALID`；`403 ERR_FORBIDDEN`；`403 ERR_REAUTH_REQUIRED`；`404 ERR_NOT_FOUND`；`409 ERR_CONFLICT`（版本冲突/非 pending）；`422 ERR_EDIT`（重校验/重分级失败）

## 7 统计

### 7.1 统计聚合

| 项 | 值 |
| --- | --- |
| 名称 | 统计聚合 |
| 方法 / 路径 | `GET /api/v1/stats` |
| 描述 | 时间窗内 KPI、趋势、分布、质量指标 |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Query 参数**：`from`/`to`（date-time，默认近 24h）、`service`（string[]）、`interval`（enum(`1m`,`5m`,`1h`,`1d`)）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| window | object | 是 | `{from:date-time, to:date-time, interval:string}` |
| kpi | object | 是 | 见下 |
| series | object | 是 | `{alerts:array, top_services:array, execution_results:object}` |
| quality | object? | 是 | `{retrieval_recall_at_k:number, retrieval_mrr:number, root_cause_hit_rate:number}`，无数据为 null |

**kpi 字段**

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| active_alerts | integer | 是 | 活跃告警 |
| alerts_by_severity | object | 是 | `{critical:int, warning:int, info:int}` |
| open_incidents | integer | 是 | 进行中事故 |
| pending_approvals | integer | 是 | 待审批 |
| automation_rate | number | 是 | 自动化率 0–1 |
| mttr_seconds | integer | 是 | MTTR |
| noise_reduction_rate | number | 是 | 降噪率 0–1 |
| approval_latency_seconds_p95 | integer | 是 | 审批时长 P95 |
| cost | object | 是 | `{tokens_total:integer, usd_total:number}` |

**示例**

```json
{ "window": {"from": "2026-12-12T08:00:00Z", "to": "2026-12-13T08:00:00Z", "interval": "1h"},
  "kpi": {"active_alerts": 128, "alerts_by_severity": {"critical": 6, "warning": 40, "info": 82},
          "open_incidents": 4, "pending_approvals": 3, "automation_rate": 0.42,
          "mttr_seconds": 720, "noise_reduction_rate": 0.87,
          "approval_latency_seconds_p95": 300, "cost": {"tokens_total": 128400, "usd_total": 0.86}},
  "series": {"alerts": [], "top_services": [], "execution_results": {"succeeded": 18, "failed": 2, "rolled_back": 1}},
  "quality": {"retrieval_recall_at_k": 0.81, "retrieval_mrr": 0.66, "root_cause_hit_rate": 0.75} }
```

**错误**：`400 ERR_INVALID`；`401 ERR_AUTH`

### 7.2 统计导出

| 项 | 值 |
| --- | --- |
| 名称 | 统计导出 |
| 方法 / 路径 | `GET /api/v1/stats/export` |
| 描述 | 导出统计为 CSV/JSON |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Query 参数**：`from`/`to`（date-time）、`service`（string[]）、`format`（enum(`csv`,`json`)，默认 csv）

**响应** `200`
- `format=csv`：`Content-Type: text/csv; charset=utf-8`，`Content-Disposition: attachment; filename="stats-<from>-<to>.csv"`；列含时间桶与各 KPI/系列值。
- `format=json`：与 §7.1 相同的 JSON 结构。

**示例**：`GET /api/v1/stats/export?from=2026-12-12T00:00:00Z&to=2026-12-13T00:00:00Z&format=csv`

**错误**：`400 ERR_INVALID`；`401 ERR_AUTH`

## 8 审计

### 8.1 审计查询

| 项 | 值 |
| --- | --- |
| 名称 | 审计查询 |
| 方法 / 路径 | `GET /api/v1/audit` |
| 描述 | 按事故/操作者/动作/时间分页查询审计（append-only） |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Query 参数**：`incident_id`（UUID）、`actor`（string）、`action`（string）、`from`/`to`（date-time）、`limit`/`cursor`/`order`（默认 ts desc）

**响应体** `200` → `ListPage<AuditEvent>`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| items | array<object> | 是 | 每项 `{id:integer, incident_id:UUID?, thread_id:string?, actor:string, action:string, payload:json?, ts:date-time}` |
| next_cursor | string? | 是 | 分页游标 |

**示例**

```json
{ "items": [
  {"id": 9001, "incident_id": "0b6c-...-e1", "thread_id": "0b6c-...-e1",
   "actor": "u-1", "action": "approve", "payload": {"plan_id": "p-55d2"}, "ts": "2026-12-13T08:03:10Z"}
], "next_cursor": null }
```

**错误**：`400 ERR_INVALID`；`401 ERR_AUTH`

## 9 健康

### 9.1 健康检查

| 项 | 值 |
| --- | --- |
| 名称 | 健康检查 |
| 方法 / 路径 | `GET /api/v1/health` |
| 描述 | 进程存活 |
| 权限 | 公开 |
| 幂等 | 是（GET） |

**响应体** `200`：`{ "status": "ok" }`（字段：`status:enum(ok)`）

### 9.2 就绪检查

| 项 | 值 |
| --- | --- |
| 名称 | 就绪检查 |
| 方法 / 路径 | `GET /api/v1/ready` |
| 描述 | 依赖可用性 |
| 权限 | 公开 |
| 幂等 | 是（GET） |

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| status | enum(`ready`,`down`) | 是 | 200=ready；503=down |
| deps | object | 是 | `{postgres:enum(ok,down), redis:enum(ok,down), worker:enum(ok,down)}` |

依赖异常返回 `503`（同结构，`status=down`）。

**示例**：`{"status":"ready","deps":{"postgres":"ok","redis":"ok","worker":"ok"}}`

### 9.3 Trace 查询

| 项 | 值 |
| --- | --- |
| 名称 | Trace 查询 |
| 方法 / 路径 | `GET /api/v1/traces/{trace_id}` |
| 描述 | 按 trace_id 返回 span 列表与失败分层（T13 可观测） |
| 权限 | viewer+ |
| 幂等 | 是（GET） |

**Path 参数**：`trace_id`（string，必填；事故链路为 `trace-<incident_id>`）

**响应体** `200`

| 字段 | 类型 | 必返 | 说明 |
| --- | --- | --- | --- |
| trace_id | string | 是 | trace 标识 |
| spans | array<object> | 是 | `{trace_id, span_id, parent_id, name, kind, attrs, start, end, status, error, duration_ms}`；kind 为 model/tool/retrieval/approval/node/ingest |
| failure_layer | enum(`retrieval`,`tool`,`model`,`runtime`)? | 是 | 有失败时按规则归层；无失败为 null |

**错误**：`401 ERR_AUTH`；`404 ERR_NOT_FOUND`

### 9.4 指标导出（Prometheus）

| 项 | 值 |
| --- | --- |
| 名称 | Prometheus 指标导出 |
| 方法 / 路径 | `GET /metrics`（根路径，非 `/api/v1`） |
| 描述 | Prometheus 文本格式；含 `ops_trace_spans_total`、`gen_ai_client_inference_usage_total_tokens`、`gen_ai_client_operation_duration_seconds`、`gen_ai_execute_tool_duration_seconds`、`ops_tool_calls_total`、`ops_hitl_pending_age_seconds`、`ops_approval_decisions_total`、`ops_rag_retrievals_total` 等 |
| 权限 | 公开（内网抓取） |
| 幂等 | 是（GET） |

**响应** `200 text/plain; version=0.0.4`

## 10 与设计文档的一致性
- 字段与枚举：`Alert/Incident/Evidence/Hypothesis/Plan/ActionExecution/Approval` 严格对应《06》表与《00》§7。
- 事故状态机：《04》`triage→…→done/escalated/failed`。
- 审批语义：approve/edit/reject、SLA、L2 再认证（《11》）。
- 统计指标：与《01》§8.1、《13》§4.1/§4.7 对齐；`/stats/export` 满足 FR-20 导出。
