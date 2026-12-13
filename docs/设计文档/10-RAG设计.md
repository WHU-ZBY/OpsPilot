---
title: OpsPilot RAG 设计
module: 知识检索（RAG）
doc_id: OPSPILOT-MOD-10
version: v0.3
date: 2026-12-13
owner: zby
status: 草案(内部)
tags: [opspilot/rag, project/aiops]
---

# OpsPilot RAG 设计

> Playbook / 历史 incident 的检索增强。离线：结构切分(父/子)→上下文增强→embedding→索引；在线：查询改写→权限范围解析→双路召回（权限/版本前置下推）→RRF→Rerank→权限断言(fail-closed)→充分性门槛→父块回带→引用→评估→动态更新→冲突解决。表结构以《06》为准；证据模型见《04》。

## 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
| --- | --- | --- | --- |
| v0.1 | 2026-12-13 | zby | 初稿（按模块设计模板重构） |
| v0.2 | 2026-12-13 | zby | 权限过滤前置到召回（下推 WHERE），末端保留 fail-closed 断言；补过滤下 ANN 召回补偿 |
| v0.3 | 2026-12-13 | zby | 新增上下文增强切分、父子块 small-to-big、充分性门槛/弃答；双分支 fail-closed 谓词 |

## 1 引言

### 1.1 编写目的
面向开发/测试，定义 RAG 全链路设计，保证检索质量、可溯源与可评估。

### 1.2 项目背景
处置方案依赖 Playbook 与历史案例；检索质量直接决定方案准确度。

### 1.3 术语与缩略语

| 术语 | 说明 |
| --- | --- |
| Chunking | 文档切分 |
| Contextual Retrieval | 上下文增强切分：embed 前给块补上下文 |
| Small-to-Big | 小块检索、回带父段合成 |
| Sufficiency | 证据是否足以支撑结论（不足则弃答） |
| 混合检索 | 关键词 + 向量双路 |
| RRF | Reciprocal Rank Fusion |
| Rerank | 精排（Cross-Encoder） |
| recall@k / MRR / nDCG | 检索评估指标 |

### 1.4 参考资料
- 《06-数据与存储》（pgvector/tsvector 索引）
- 《04》《07》（证据/工具）
- 企业/医疗 RAG 实战（Chunking+Hybrid+Rerank+溯源）；生产级 RAG 双路召回+RRF；RAG 评估指标

## 2 模块概述

### 2.1 功能描述
离线：解析→结构切分(父/子)→上下文增强→embedding→索引；在线：查询改写→权限范围解析→双路召回（权限/版本前置）→融合→Rerank→权限断言→充分性门槛→父块回带→组装→引用。检索结果作为可引用证据；证据不足则弃答/转人工，不臆造。

### 2.2 设计目标

| 类别 | 目标 |
| --- | --- |
| 功能 | 高召回 + 高排序质量 + 可溯源 |
| 性能 | 检索延迟可控；Top-K 与父块回带预算 |
| 质量 | recall@k / MRR / nDCG 可量化、可门禁 |
| 可信 | 证据不足显式弃答，不带病出方案 |
| 适配 | 切分贴合 playbook 结构（步骤/命令/表格） |

### 2.3 设计约束
pgvector + tsvector（不引独立向量库）；单租户；权限/版本为**检索前置**确定性过滤（下推 SQL WHERE），末端再做 fail-closed 断言；小块检索回带父段（small-to-big）；充分性不足显式弃答。

## 3 模块架构

### 3.1 在系统中的位置
见《03》C4：作为 Planner 的前置检索（《04》Graph·plan）。

### 3.2 内部结构

**图 3-1　在线检索链路**

```mermaid
flowchart LR
  Q["Query 改写"] --> ACL["权限范围解析<br/>principal→allowed scope"]
  ACL --> KW["关键词召回<br/>tsvector/BM25<br/>WHERE 权限/版本/租户"]
  ACL --> VC["向量召回<br/>pgvector<br/>WHERE 权限/版本/租户"]
  KW --> F["RRF 融合"]
  VC --> F
  F --> RR["Rerank(Cross-Encoder)"]
  RR --> GATE["权限断言<br/>fail-closed"]
  GATE --> SGT{"充分性门槛<br/>足够?"}
  SGT -- 否 --> ABST["弃答/转人工<br/>(不臆造)"]
  SGT -- 是 --> EXP["父块回带<br/>small-to-big"]
  EXP --> ASS["上下文组装"]
  ASS --> EV["Evidence(引用)"]
```

**图 3-2　离线入库链路**

```mermaid
flowchart LR
  DOC["Playbook/历史案例"] --> PARSE["解析(结构/标题)"]
  PARSE --> SPLIT["结构切分<br/>父段 + 子块"]
  SPLIT --> CTX["上下文增强<br/>(补位置/主题)"]
  CTX --> EMB["Embedding"]
  EMB --> IDX["索引<br/>pgvector + GIN"]
```

### 3.3 依赖关系

| 依赖方 / 被依赖 | 说明 |
| --- | --- |
| Postgres(pgvector/tsvector) | 索引与检索 |
| Embedding 服务 | 向量化 |
| Planner《09》 | 消费检索结果 |

## 4 功能设计

### 4.1 功能清单

| 功能编号 | 功能名称 | 功能描述 | 优先级 | 对应需求 |
| --- | --- | --- | --- | --- |
| F-01 | 文档入库与结构切分 | 解析/父段+子块/元数据/索引 | 高 | FR-5 |
| F-02 | 混合召回 | 关键词+语义双路 | 高 | FR-5 |
| F-03 | 融合与 Rerank | RRF + Cross-Encoder | 高 | FR-5 |
| F-04 | 权限/版本过滤 | 召回前下推 + fail-closed 断言（双分支同谓词） | 高 | FR-5/安全 |
| F-05 | 评估 | recall@k/MRR/nDCG + faithfulness/context P-R/弃答准确率 | 中 | FR-11 |
| F-06 | 动态更新 | 增量/影子索引/回滚 | 中 | FR-9 |
| F-07 | 上下文增强切分 | embed 前为每块补上下文（位置/主题） | 中 | FR-5 |
| F-08 | 充分性门槛/弃答 | 证据不足→弃答/转人工，不臆造 | 高 | FR-5/FR-11 |
| F-09 | 父块回带 | 子块命中回带父段合成（small-to-big） | 中 | FR-5 |

### 4.2 业务流程

```mermaid
flowchart TB
  A["Query 改写"] --> ACL["权限范围解析<br/>principal→scope(缓存)"]
  ACL --> B["双路召回<br/>WHERE 权限/版本/租户"]
  B --> C["RRF 融合"]
  C --> D["Rerank Top-K"]
  D --> E{"权限断言<br/>全部在授权范围?"}
  E -- 否 --> X["剔除越权项 + 告警"]
  E -- 是 --> S{"充分性门槛<br/>足够?"}
  X --> S
  S -- 否 --> ABST["弃答 / 转人工"]
  S -- 是 --> P["父块回带<br/>small-to-big"]
  P --> F["组装 + 引用"]
  F --> G["产出 Evidence"]
```

### 4.3 时序图（在线检索）

```mermaid
sequenceDiagram
  participant P as Planner
  participant R as Retriever
  participant DB as Postgres
  P->>R: retrieve(query, principal, filters)
  R->>R: Query 改写 + 解析权限范围(缓存)
  R->>DB: 关键词召回 + 向量召回(WHERE 权限/版本/租户)
  DB-->>R: 候选集(已授权)
  R->>R: RRF + Rerank + 权限断言(fail-closed)
  R->>R: 充分性判定(不足→弃答)
  R->>DB: 父块回带(small-to-big)
  R-->>P: docs(含引用/父段)
```

## 5 接口设计

> 细节见《接口文档》。

### 5.1 对外接口（清单）

| 接口 | 职责 | 详见 |
| --- | --- | --- |
| retriever.retrieve(query, principal, filters) | 检索（改写+权限+断言+充分性+父块回带） | 《接口文档》 |
| ingest.upsert(doc) | 入库（切分/上下文增强/索引） | 《接口文档》 |

### 5.2 内部接口
查询改写 → 权限解析 → 召回（前置过滤）→ 融合 → Rerank → 断言 → 充分性门槛 → 父块回带（组件流水线）。

### 5.3 依赖的外部接口
Embedding 服务；Postgres。

## 6 数据设计

### 6.1 涉及数据表

| 表 | 用途 | 详见 |
| --- | --- | --- |
| `playbooks` / `playbook_chunks` | 文档与切分(embedding+tsv+父子块) | 《06》§6.9/§6.10 |

### 6.2 核心数据结构
`Chunk{content, embedding, tsv, meta(service/version/permission), parent_id, chunk_role(parent|child), heading_path, context_header}`；子块用于召回，命中回带父段（small-to-big）；检索结果转 `Evidence(source_type=playbook)`。

### 6.3 数据字典 / 枚举

| 字段/枚举 | 取值 | 说明 |
| --- | --- | --- |
| source_type | playbook | 证据来源 |
| chunk_role | parent / child | 父段与检索子块 |
| 充分性 | sufficient / insufficient | 门槛判定结果（不足则弃答） |
| 过滤维度 | service / version / tenant / permission | 下推召回 SQL；permission 另做末端断言 |

## 7 详细设计

### 7.1 类/组件职责

| 组件 | 职责 |
| --- | --- |
| Ingestor | 解析/结构切分(父/子)/上下文增强/索引/更新 |
| Retriever | 改写 + 权限解析 + 双路召回(前置过滤) + 融合 + Rerank + 断言 + 父块回带 |
| SuffGate | 充分性判定与弃答 |
| Evaluator | 检索 + 生成侧质量评估 |

### 7.2 关键函数

| 函数 | 功能 | 输入 | 返回 | 处理逻辑 | 异常 |
| --- | --- | --- | --- | --- | --- |
| `chunk(doc)` | 结构切分 | doc | parents,children | 父段+子块+heading_path | — |
| `contextualize(chunk,doc)` | 上下文增强 | chunk,doc | text_for_embed | 补位置/主题(离线 LLM) | 失败→原文本 |
| `hybrid_recall(q)` | 双路召回 | query | candidates | 关键词+向量并行 | 单路失败降级 |
| `rrf_merge` | 融合 | rankings | ranking | RRF 合并 | — |
| `rerank(q, cands)` | 精排 | query,cands | ranked | Cross-Encoder Top-K | 超时→用融合结果 |
| `assess_sufficiency(q,docs)` | 充分性判定 | query,docs | verdict | 覆盖/证据强度判定 | 不确定→insufficient |
| `expand_parent(hits)` | 父块回带 | hits | docs | 子块→父段→去重 | 父缺→回退子块 |
| `retrieve` | 检索 | query,principal,filters | docs | 改写→权限→召回(前置)→融合→精排→断言→充分性→回带 | 空/不充分→弃答；权限失败→拒绝 |

### 7.3 核心算法
- **查询改写**：补全服务/指标/时间窗/现象后再检索；可选 multi-query 取并集（HyDE 列二期）。
- **上下文增强切分（Contextual Retrieval）**：embed 前用 LLM 为每块补"所属文档/章节/主题"，显著提升小块召回；仅离线做，成本可控。
- **父子块 / Small-to-Big**：子块(≈150–300 token)建向量便于匹配，命中后回带父段供合成；由 `parent_id`/`chunk_role` 支撑。
- **RRF**：`score = Σ 1/(k + rank_i)`，合并两路排名。
- **Cross-Encoder Rerank**：query+候选联合编码打分，仅对 Top-K 计算。
- **充分性门槛（Sufficiency Gate）**：relevance≠sufficiency；按"是否覆盖 query 所需事实/步骤"判定，不足→弃答/转人工，避免带病出方案。
- **前置过滤下的 ANN 召回**：HNSW 叠加 WHERE 属"先近似后过滤"，重过滤会压低有效 Top-K；用 pgvector 迭代扫描（`iterative_scan` / `relaxed_order`）或适度 over-fetch 补偿，保证过滤后仍满足 Top-K 召回。
- 复杂度：召回 O(N) 近似最近邻；Rerank O(K)。

## 8 非功能性设计

### 8.1 性能
HNSW 索引；候选池/Rerank 保留数/父块回带/上下文预算分开控制；上下文增强与 embedding 仅离线，不占在线延迟。
### 8.2 可靠性
单路召回失败降级为另一路；Rerank 超时回退融合结果；检索为空或充分性不足→弃答/转人工，不臆造；父块缺失回退子块。
### 8.3 安全
权限为**前置**控制：查询期解析 principal→授权范围并下推到召回 SQL 的 WHERE（索引级）；同一 fail-closed 谓词 AND 进关键词与向量两支，只融合已授权 rank，任一分支权限解析失败即整体拒绝；Rerank 后做 fail-closed 断言，越权项剔除并告警；权限解析失败即拒绝（不 fail-open）；跨租户按 tenant 隔离。后置过滤会导致 Top-K 塌缩、越权内容进入 Reranker，并把安全压在单点上，故不采用。
### 8.4 日志
记录召回/融合/精排各阶段耗时与 Top-K、充分性判定结果、父块回带命中率，便于失败分层定位。

## 9 异常处理设计

| 异常场景 | 触发条件 | 处理策略 | 错误码 |
| --- | --- | --- | --- |
| 召回为空 | 无匹配 | 弃答/提示无依据 | WARN_EMPTY |
| 单路失败 | 向量或关键词异常 | 另一路兜底 | ERR_RECALL |
| Rerank 超时 | 精排异常 | 回退融合结果 | WARN_RERANK |
| 证据不充分 | 充分性门槛=insufficient | 弃答/转人工（附 Top 证据） | WARN_INSUFF |
| 父块缺失 | parent_id 无对应父段 | 回退子块 | WARN_PARENT |
| 上下文增强失败 | 离线 LLM 异常 | 用原块 embed | ERR_CTXCHUNK |
| 更新冲突 | 影子索引不一致 | 回滚旧版本 | ERR_INDEX |

## 10 部署与配置
pgvector 扩展 + HNSW；tsvector GIN；embedding 维度；Top-K/预算、父块展开预算、充分性阈值配置。

## 11 测试要点
- 切分：结构边界、表格/命令/代码块不截断；父段/子块关系正确。
- 上下文增强：补上下文后小块召回较基线提升（A/B）。
- 父子块：命中回带父段、父缺回退子块。
- 召回：关键词精确命中 + 向量语义泛化。
- 融合/精排：RRF 与 Rerank 提升排序质量。
- 过滤：双分支同一谓词下无越权候选进入 Reranker；末端断言拦截漏网项；权限解析失败整体拒绝；重过滤下 Top-K 不塌缩（覆盖迭代扫描/over-fetch）。
- 充分性/弃答：无关 query 弃答而非臆造；答案引用可溯源。
- 评估：recall@k / MRR / nDCG + faithfulness / context precision-recall / 弃答准确率达基线。

## 12 附录
（gold set 说明、检索评估报告）

### 12.1 二期扩展
- 查询侧：HyDE、multi-query 融合、查询-文档术语映射。
- 索引侧：ColBERT/晚交互、LTR 学习排序、GraphRAG。
- 运行侧：选择性 Rerank（按歧义/预算跳精排）、语义缓存。
