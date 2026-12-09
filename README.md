# OpsPilot

LangGraph-based AIOps multi-agent system: alert triage → parallel root-cause investigation →
playbook RAG → risk-gated human approval (HITL) → idempotent execution → verify → postmortem feedback.

## Quickstart

```bash
uv sync
cp .env.example .env   # then fill OPENCODE_API_KEY
uv run pytest
uv run ruff check .
uv run mypy src tests
```

## Docs

- `docs/需求文档/01-需求文档.md`
- `docs/设计文档/02-技术选型.md`
- `docs/设计文档/03-系统架构.md`
- `docs/设计文档/04-State设计.md`
- `docs/设计文档/05-Agent流程与Graph.md`
