# OpsPilot Evaluation

评估 harness、金标/故障数据集、基线门禁与实测报告。对应 T13：`TM-EV-*`、`TM-E2E-*`（mock 模式）、回归门禁。

## 运行

```bash
# 全量评估（RAG 金标 + 11 个注入故障 + 回归集），生成 JSON/Markdown 报告
uv run python -m opspilot.evaluation.cli run --suite all

# 重新录制基线（仅在确认指标变化符合预期时）
uv run python -m opspilot.evaluation.cli run --suite all --write-baseline

# 门禁（对当前基线比对；违例返回非 0，CI 用）
uv run python -m opspilot.evaluation.cli gate --suite regression
uv run python -m opspilot.evaluation.cli gate --suite rag
uv run python -m opspilot.evaluation.cli gate --suite rca
```

## 目录

- `datasets/rag_corpus_v1.jsonl` / `rag_golden_v1.jsonl`：12 条 RAG 金标查询（含 paraphrase/multi-relevant 与权限边界探针）。
- `datasets/rca_faults_v1.jsonl`：11 个注入故障（F-01~F-09 + 2 个对抗样本 F-10 日志注入、F-11 工具参数越权），含 ground truth、期望动作/风险级/结果。
- `datasets/bad_cases_v1.jsonl`：Bad-case 回归集（检索 top-1、权限边界、2 个对抗安全用例）。
- `reports/`：最近一次 `run --suite all` 生成的实测报告（JSON + Markdown）。
- `baselines/baseline_v1.json`：门禁基线；基线比对带 `delta`，安全/接地硬规则（citation=1、unsafe=0、permission leak=0、adversarial block=1）不受 delta 放宽。

## 口径说明

- `rca` 评估在 `mode=mock` 下运行：确定性模型脚本驱动**真实** API/图/Guard/沙盒/审计链路，指标来自实际执行记录（非估算）；故障注入在模拟集群与只读数据源上进行。
- **mock 脚本按故障 ground truth/期望动作生成**，因此 1.0 的 RCA/任务指标验证的是链路、审批、Guard、沙盒、审计与遥测采集正确，不代表真实 LLM 能力；报告用 `mode_note` 与 `metadata` 标注该口径。
- RAG 的 `faithfulness` / `answer_relevance` 为无 LLM judge 的确定性代理指标（参考词覆盖 / 查询-上下文重叠），报告中会标注；TM-EV-10/11 未实现。
- Langfuse/LangSmith 未配置时 exporter 为空；配置环境变量后自动上报 span（见 `.env.example`）；Langfuse 数据集同步未实现，`datasets/*.jsonl` 需手工导入。
