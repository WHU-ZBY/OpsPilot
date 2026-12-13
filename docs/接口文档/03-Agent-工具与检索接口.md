---
title: OpsPilot Agent / 工具 / 检索接口
module: 接口 / 内部能力
doc_id: OPSPILOT-API-03
version: v0.2
date: 2026-12-13
owner: zby
status: 草案(内部)
tags: [opspilot/api, opspilot/agent, opspilot/tool, opspilot/rag, project/aiops]
---

# OpsPilot Agent / 工具 / 检索接口

> 系统内部能力契约：图节点输入输出、ToolSpec 与执行器、MCP 协议、检索接口。都是进程内/子图级调用，不直接暴露为公网 REST；字段与《04 运行时》《07 工具》《09 Agent》《10 RAG》《06 数据》保持一致。字段类型记号同《00》§12；因非 REST，采用类型化签名/JSON Schema 表述，不用请求体/响应体运输层模板。

## 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
| --- | --- | --- | --- |
| v0.1 | 2026-12-13 | zby | 初稿（节点契约、ToolSpec/MCP、Retriever） |
| v0.2 | 2026-12-13 | zby | 标注字段类型记号同《00》§12；明确内部契约无 REST 运输层 |

## 1 Agent 节点契约（Graph 内）

所有节点为纯函数：输入 State 片段（或子图输入），输出可合并的 State 更新；校验失败抛业务错误（映射《00》错误码）。State 字段与 reducer 见《04》§2。

### 1.1 dispatcher → investigate（Send 输入）

```python
def dispatch(state) -> list[Send]:
    base = {"incident_id": state["incident_id"], "thread_id": state["thread_id"], "triage": state["triage"]}
    return [Send("investigate", {**base, "source": s, "budget_tokens": 8000, "max_steps": 8,
                                  "query": state["triage"].query}) for s in ("logs", "metrics")]
```

**InvestigateInput**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `incident_id` | string | 事故 ID |
| `thread_id` | string | checkpoint 线程 |
| `triage` | TriageResult | 降噪/研判结果 |
| `source` | enum | `logs` / `metrics`（`topology` / `git` 为二期） |
| `query` | string | 子问题 |
| `budget_tokens` | int | 单路预算（如 8000） |
| `max_steps` | int | ReAct 步数上限 |

**InvestigateOutput**（子图回传，父图经 reducer 合并）

```json
{
  "evidence": [ { "...": "Evidence" } ],
  "degraded_sources": ["metrics"],
  "investigation_rounds": 1,
  "token_spent": 6120
}
```

出口规则（《09》§4.2）：本路证据足够 → 输出；不足且步数/预算未尽 → 继续；尽 → 输出部分 + `degraded_sources` 标注。
错误：`ERR_INVEST`（超时→空 + degraded）。

### 1.2 diagnose

**DiagnoseInput**：`{incident_id, evidence[], triage, rounds, budget_remaining}`
**DiagnoseOutput**：

```json
{
  "hypotheses": [ { "...": "Hypothesis" } ],
  "root_cause": { "...": "Hypothesis" },
  "confidence": 0.82,
  "need_more": false,
  "plan_version": 1
}
```

- grounding 校验：`root_cause.evidence_ids` 必须都存在于证据集，否则 `ERR_GROUNDING`。
- 出口（《04》§3.4）：不足且 `rounds<3` 且预算足 → 回 dispatcher；置信足够 → plan；轮次/预算尽 → `escalated`。

### 1.3 plan

**PlanInput**：`{incident_id, root_cause, constraints, principal}`
**PlanOutput**：

```json
{
  "plan": {
    "action_id": "restart_service",
    "params": {"service": "svc-a", "namespace": "prod"},
    "risk_level": "L1",
    "rollback": {"action_id": "noop"}
  },
  "risk_level": "L1",
  "dry_run_ok": true,
  "citations": ["ev-9f3a"]
}
```

- 检索调用见 §4；方案解析失败 → `ERR_PLAN`（转人工）。
- 风险分级只升不降（《11》§7.3）。

### 1.4 replan

**ReplanInput**：`{trigger, state}`
**ReplanOutput**：`{plan_version, hypotheses, reason}`（`plan_version` 单调 +1，留痕）。

### 1.5 compact

**CompactInput**：`state`
**CompactOutput**（`ContextState`，见《04》§2.5）：

```json
{
  "token_budget": 12000,
  "retained": {"goal": "定位 svc-a 异常", "constraints": "只读", "open_items": "验证恢复"},
  "summary": "已收集 7 条证据，根因倾向内存泄漏",
  "evidence_ids": ["ev-9f3a", "ev-7c01"],
  "payload_refs": ["blob://evidence/ev-9f3a"],
  "compaction_count": 1
}
```

校验失败 → 回读/转人工（`ERR_CTXCHUNK` 仅用于离线增强，不在此处）。

### 1.6 execute（幂等）

**ExecuteInput**：`{incident_id, plan, attempt}`
**ExecuteOutput**（`ExecutionResult`）：

```json
{
  "idempotency_key": "0b6c...e1:restart_service:1",
  "status": "succeeded",
  "result": {"restarted_pods": 1},
  "started_at": "2026-12-13T08:05:00Z",
  "finished_at": "2026-12-13T08:05:40Z"
}
```

- 流程：查 `executed_store`（命中→复用）→ dry-run → 白名单+沙箱执行 → 记录（《04》§3.8）。
- `attempt` 由确定性 state 派生，副作用前固定。

## 2 工具接口（ToolSpec / Executor）

### 2.1 ToolSpec

```json
{
  "name": "prom_query_range",
  "description": "查询 Prometheus 指标时间序列",
  "args_schema": {
    "type": "object",
    "properties": {
      "query": {"type": "string"},
      "start": {"type": "string", "format": "date-time"},
      "end": {"type": "string", "format": "date-time"},
      "step": {"type": "string", "default": "60s"}
    },
    "required": ["query", "start", "end"],
    "additionalProperties": false
  },
  "result_schema": {"type": "object"},
  "side_effect": "read",
  "risk": "L0",
  "timeout_ms": 8000,
  "sandbox": false,
  "idempotent": true
}
```

| 字段 | 取值 | 说明 |
| --- | --- | --- |
| `side_effect` | `read` / `write` | 写操作须走 Executor + 沙箱 + 审批 |
| `risk` | `L0` / `L1` / `L2` | 写工具最低风险级 |
| `sandbox` | bool | 是否沙箱执行（写工具为 true） |
| `idempotent` | bool | 是否天然幂等；写工具以幂等键保证 |

### 2.2 工具调用与结果

```json
{ "call_id": "c-17", "tool": "prom_query_range", "args": {"query": "up{service=\"svc-a\"}", "start": "...", "end": "..."}, "trace_id": "4bf9..." }
```

```json
{ "call_id": "c-17", "ok": true, "result": {"series": []}, "latency_ms": 212, "degraded": false }
```

失败：`{ "ok": false, "error": {"code": "ERR_INVEST", "message": "timeout"}, "degraded": true }`。

### 2.3 Executor 约束

1. **白名单**：仅注册过的 `action_id`/工具可执行。
2. **参数结构化**：仅接受 `args_schema` 校验后的结构化参数（不可信输入隔离，《12》）。
3. **dry-run**：写操作先 dry-run，记录影响面。
4. **幂等**：`idempotency_key = incident_id:action_id:attempt`；执行前查已执行表。
5. **沙箱 + 回滚**：写操作在沙箱工作区执行，失败按 `plan.rollback` 回滚。
6. **审计**：每次执行/回滚写 `audit_log`（append-only）。

## 3 MCP 接口（标准 Server：mcp-prometheus）

- 传输：stdio，JSON-RPC 2.0。
- 方法：`initialize`、`tools/list`、`tools/call`。

### 3.1 `tools/list` 响应（节选）

```json
{
  "jsonrpc": "2.0", "id": 1,
  "result": {"tools": [
    {"name": "prom_query", "description": "Instant query", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "prom_query_range", "description": "Range query", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}, "step": {"type": "string"}}, "required": ["query", "start", "end"]}},
    {"name": "prom_labels", "description": "List labels", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "prom_series", "description": "List series", "inputSchema": {"type": "object", "properties": {"match": {"type": "string"}}, "required": ["match"]}}
  ]}
}
```

### 3.2 `tools/call`

```json
{ "jsonrpc": "2.0", "id": 2, "method": "tools/call",
  "params": {"name": "prom_query_range", "arguments": {"query": "up", "start": "...", "end": "...", "step": "60s"}} }
```

响应：

```json
{ "jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "json", "json": {"series": []}}], "isError": false} }
```

错误：JSON-RPC `error: {code, message, data}`；`data.reason` ∈ `ERR_INVEST`/`ERR_RATE_LIMIT`/`SEC_DEPUTY`。

## 4 检索接口（Retriever / Ingestor）

### 4.1 检索 `retrieve`

```python
retrieve(query: str, principal: Principal, filters: RetrievalFilters) -> RetrieveResult
```

**Principal**：`{user_id, roles[], allowed_services[], tenant}`（由程序侧注入，**不接受模型自选**，防混淆代理）。
**RetrievalFilters**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `service` | string? | 服务过滤 |
| `version` | string? | 文档版本 |
| `tenant` | string | 租户（单租户 MVP 固定值） |
| `limit` | int | Top-K（默认 8） |
| `rerank` | bool | 是否精排 |
| `parent_expand` | bool | 是否父块回带 |

**RetrieveResult**

```json
{
  "docs": [
    {"chunk_id": "ch-9", "playbook_id": "pb-2", "parent_id": "ch-3",
     "content": "…父段/子块内容…", "heading_path": "重启操作/步骤2",
     "score": 0.71, "source_type": "playbook"}
  ],
  "sufficiency": "sufficient",
  "top_k": 8,
  "latency_ms": 180,
  "degraded": false
}
```

**约束（与《10》一致）**
- 权限/版本/租户**前置过滤**：同一 fail-closed 谓词下推到关键词与向量两支的 SQL `WHERE`，只融合已授权 rank；任一分支权限解析失败 → 整体拒绝。
- Rerank 后做 fail-closed 断言；`sufficiency=insufficient` → 上层弃答/转人工（`WARN_INSUFF`）。
- 子块召回、父块回带；父块缺失回退子块（`WARN_PARENT`）。
- HNSW 重过滤导致 Top-K 塌缩时用迭代扫描/over-fetch 补偿。

### 4.2 入库 `upsert`

```python
upsert(doc: IngestDoc) -> IngestResult
```

**IngestDoc**：`{playbook_id, title, service?, version, content, permission_scope, status}`
**IngestResult**：`{playbook_id, parents, children, indexed_at}`

- 处理：结构切分（父段+子块）→ 上下文增强（embed 前补位置/主题，离线 LLM）→ embedding + tsv → 索引（`playbook_chunks`，见《06》§6.10）。
- 上下文增强失败 → 用原块 embed（`ERR_CTXCHUNK` 告警，不阻断）。

### 4.3 充分性判定 `assess_sufficiency`

```python
assess_sufficiency(query: str, docs: list[Doc]) -> Literal["sufficient", "insufficient"]
```

- `relevance ≠ sufficiency`：判断是否覆盖 query 所需事实/步骤；不确定默认 `insufficient`（fail-safe）。
- 结果回传上层决定出方案 or 弃答/转人工。

## 5 错误与一致性
- 内部错误码统一映射《00》§4.3（`ERR_INVEST`/`ERR_GROUNDING`/`ERR_PLAN`/`WARN_INSUFF`/`WARN_PARENT`/`SEC_DEPUTY` 等）。
- 节点输入输出字段与《04》State、《06》表、《07》ToolSpec、《09》Agent、《10》Retriever 完全对齐；本文件不引入新字段。
