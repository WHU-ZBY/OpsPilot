# 领域文档（Domain Docs）

说明工程技能在探索代码库时，应如何消费本仓库的领域文档。

## 探索前先读这些

- 仓库根 **`CONTEXT.md`**；或
- 若存在 **`CONTEXT-MAP.md`**：它指向每个上下文对应的 `CONTEXT.md`，读取与当前主题相关的那几份。
- **`docs/adr/`**：读取与你即将改动区域相关的 ADR。多上下文仓库还要看 `src/<context>/docs/adr/` 下与上下文相关的决策。

若这些文件不存在，**静默继续**：不要提示缺失，也不要主动建议创建。`/domain-modeling`（经 `/grill-with-docs`、`/improve-codebase-architecture` 进入）会在术语或决策真正被敲定时**按需惰性创建**。

## 文件结构

单上下文仓库（本仓库即此类）：

```
/
├── CONTEXT.md
├── docs/adr/
│   ├── 0001-....md
│   └── 0002-....md
└── src/
```

多上下文仓库（根存在 `CONTEXT-MAP.md`）：

```
/
├── CONTEXT-MAP.md
├── docs/adr/                ← 系统级决策
└── src/
    ├── <上下文A>/
    │   ├── CONTEXT.md
    │   └── docs/adr/        ← 上下文级决策
    └── <上下文B>/
        ├── CONTEXT.md
        └── docs/adr/
```

## 使用术语表的词汇

输出中命名领域概念（issue 标题、重构提案、假设、测试名）时，使用 `CONTEXT.md` 中定义的说法，不要漂移到术语表明确回避的同义词。

若所需概念尚未进入术语表，这是一个信号：要么你在发明项目并不使用的语言（重新考虑），要么确有缺口（记下来交给 `/domain-modeling`）。

## 标记 ADR 冲突

若你的输出与既有 ADR 相悖，显式指出而非静默覆盖：

> _与 ADR-0007（事件溯源订单）冲突——但值得重开，因为……_
