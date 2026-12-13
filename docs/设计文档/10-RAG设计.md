---
title: OpsPilot RAG 设计
module: 知识检索（RAG）
doc_id: OPSPILOT-MOD-10
version: v0.1
date: 2026-12-13
owner: zby
status: 草案(内部)
tags: [opspilot/rag, project/aiops]
---

# OpsPilot RAG 设计

> Playbook / 历史 incident 的检索增强：切分 → 双路召回 → RRF 融合 → Rerank → 权限/版本过滤 → 引用 → 评估 → 动态更新 → 冲突解决。表结构以《06》为准；证据模型见《04》。

## 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
| --- | --- | --- | --- |
| v0.1 | 2026-12-13 | zby | 初稿（按模块设计模板重构） |

## 1 引言

### 1.1 编写目的
面向开发/测试，定义 RAG 全链路设计，保证检索质量、可溯源与可评估。

### 1.2 项目背景
处置方案依赖 Playbook 与历史案例；检索质量直接决定方案准确度。

### 1.3 术语与缩略语

| 术语 | 说明 |
| --- | --- |
| Chunking | 文档切分 |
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
入库：解析→切分→embedding→索引；在线：查询→双路召回→融合→Rerank→组装→引用。检索结果作为可引用证据。

### 2.2 设计目标

| 类别 | 目标 |
| --- | --- |
| 功能 | 高召回 + 高排序质量 + 可溯源 |
| 性能 | 检索延迟可控；Top-K 预算 |
| 质量 | recall@k / MRR / nDCG 可量化、可门禁 |

### 2.3 设计约束
pgvector + tsvector（不引独立向量库）；单租户；权限/版本确定性过滤。

## 3 模块架构

### 3.1 在系统中的位置
见《03》C4：作为 Planner 的前置检索（《04》Graph·plan）。

### 3.2 内部结构

```mermaid
flowchart LR
  Q["Query"] --> KW["关键词召回<br/>tsvector/BM25"]
  Q --> VC["向量召回<br/>pgvector"]
  KW --> F["RRF 融合"]
  VC --> F
  F --> RR["Rerank(Cross-Encoder)"]
  RR --> FL["权限/版本过滤"]
  FL --> ASS["上下文组装"]
  ASS --> EV["Evidence(引用)"]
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
| F-01 | 文档入库与切分 | 解析/切分/元数据/索引 | 高 | FR-5 |
| F-02 | 混合召回 | 关键词+语义双路 | 高 | FR-5 |
| F-03 | 融合与 Rerank | RRF + Cross-Encoder | 高 | FR-5 |
| F-04 | 过滤 | service/版本/权限 | 高 | FR-5/安全 |
| F-05 | 评估 | recall@k/MRR/nDCG | 中 | FR-11 |
| F-06 | 动态更新 | 增量/影子索引/回滚 | 中 | FR-9 |

### 4.2 业务流程

```mermaid
flowchart TB
  A["Query 理解/改写"] --> B["双路召回"]
  B --> C["RRF 融合"]
  C --> D["Rerank Top-K"]
  D --> E["权限/版本过滤"]
  E --> F["组装 + 引用"]
  F --> G["产出 Evidence"]
```

### 4.3 时序图（在线检索）

```mermaid
sequenceDiagram
  participant P as Planner
  participant R as Retriever
  participant DB as Postgres
  P->>R: retrieve(query, filters)
  R->>DB: 关键词召回 + 向量召回
  DB-->>R: 候选集
  R->>R: RRF + Rerank + 过滤
  R-->>P: ranked docs(含引用)
```

## 5 接口设计

> 细节见《接口文档》。

### 5.1 对外接口（清单）

| 接口 | 职责 | 详见 |
| --- | --- | --- |
| retriever.retrieve(query, filters) | 检索 | 《接口文档》 |
| ingest.upsert(doc) | 入库/更新 | 《接口文档》 |

### 5.2 内部接口
召回 → 融合 → Rerank → 过滤（组件流水线）。

### 5.3 依赖的外部接口
Embedding 服务；Postgres。

## 6 数据设计

### 6.1 涉及数据表

| 表 | 用途 | 详见 |
| --- | --- | --- |
| `playbooks` / `playbook_chunks` | 文档与切分(embedding+tsv) | 《06》§5.1 |

### 6.2 核心数据结构
`Chunk{content, embedding, tsv, meta(service/version/permission)}`；检索结果转 `Evidence(source_type=playbook)`。

### 6.3 数据字典 / 枚举

| 字段/枚举 | 取值 | 说明 |
| --- | --- | --- |
| source_type | playbook | 证据来源 |
| 过滤维度 | service / version / permission | 确定性过滤 |

## 7 详细设计

### 7.1 类/组件职责

| 组件 | 职责 |
| --- | --- |
| Ingestor | 解析/切分/索引/更新 |
| Retriever | 双路召回 + 融合 + Rerank + 过滤 |
| Evaluator | 检索质量评估 |

### 7.2 关键函数

| 函数 | 功能 | 输入 | 返回 | 处理逻辑 | 异常 |
| --- | --- | --- | --- | --- | --- |
| `chunk(doc)` | 切分 | doc | chunks | 结构优先+父子块+重叠 | — |
| `hybrid_recall(q)` | 双路召回 | query | candidates | 关键词+向量并行 | 单路失败降级 |
| `rrf_merge` | 融合 | rankings | ranking | RRF 合并 | — |
| `rerank(q, cands)` | 精排 | query,cands | ranked | Cross-Encoder Top-K | 超时→用融合结果 |
| `retrieve` | 检索 | query,filters | docs | 召回→融合→精排→过滤 | 空/低分→降级 |

### 7.3 核心算法
- **RRF**：`score = Σ 1/(k + rank_i)`，合并两路排名。
- **Cross-Encoder Rerank**：query+候选联合编码打分，仅对 Top-K 计算。
- 复杂度：召回 O(N) 近似最近邻；Rerank O(K)。

## 8 非功能性设计

### 8.1 性能
HNSW 索引；候选池/Rerank 保留数/上下文预算三量分开控制。
### 8.2 可靠性
单路召回失败降级为另一路；Rerank 超时回退融合结果；检索为空→降级不臆造。
### 8.3 安全
权限/版本过滤在检索链路确定性执行；跨租户隔离。
### 8.4 日志
记录召回/融合/精排各阶段耗时与 Top-K，便于失败分层定位。

## 9 异常处理设计

| 异常场景 | 触发条件 | 处理策略 | 错误码 |
| --- | --- | --- | --- |
| 召回为空 | 无匹配 | 降级/提示无依据 | WARN_EMPTY |
| 单路失败 | 向量或关键词异常 | 另一路兜底 | ERR_RECALL |
| Rerank 超时 | 精排异常 | 回退融合结果 | WARN_RERANK |
| 更新冲突 | 影子索引不一致 | 回滚旧版本 | ERR_INDEX |

## 10 部署与配置
pgvector 扩展 + HNSW；tsvector GIN；embedding 维度；Top-K/预算配置。

## 11 测试要点
- 切分：结构边界、表格/代码块不截断。
- 召回：关键词精确命中 + 向量语义泛化。
- 融合/精排：RRF 与 Rerank 提升排序质量。
- 过滤：权限/版本正确生效。
- 评估：recall@k / MRR / nDCG 达基线。

## 12 附录
（gold set 说明、检索评估报告）
