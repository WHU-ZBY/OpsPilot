# OpsPilot Sandbox

故障注入沙盒、一键注入 CLI、`--mock` 演示栈与 Prometheus/Loki/Grafana 配置。对应 T13：FR-12、`TM-E2E-*`。

## 一键运行（Docker Compose，mock 演示栈）

```bash
docker compose up --build
```

- 控制台：http://127.0.0.1:8000 （默认账号 `admin/admin`）
- Prometheus：http://127.0.0.1:9090 · Grafana：http://127.0.0.1:3000 （`admin/admin`，Dashboard: OpsPilot Observability）
- `api` 以 `sandbox/demo.py --mock --fault ${FAULT_ID:-F-01}` 启动（确定性模型+模拟故障集群）；`fault-injector` 在 API 健康后自动向 `/api/v1/ingest/alerts` 注入对应告警。
- 切换故障：`FAULT_ID=F-06 docker compose up --build`（F-06 为 L2 审批 + reauth，可在控制台审批完成闭环）。
- 可观测量：`GET /metrics`（Prometheus 文本格式）与 `GET /api/v1/traces/trace-<incident_id>`（trace + failure_layer）。

> 说明：本机/CI 无 Docker 时无法实测 compose 启动；本地可用 `uv run python sandbox/demo.py --mock --fault F-01` 直接启动同一 mock 演示栈，并运行 `scripts/contract_smoke.py` / `scripts/perf_smoke.py` 验证。

## 本地 `--mock` 演示（无需 Docker）

```bash
# 终端 1：启动 mock 控制台（预载指定故障的确定性运行时）
uv run python sandbox/demo.py --mock --fault F-01

# 终端 2：一键注入告警
uv run python sandbox/inject_fault.py --fault F-01 --base-url http://127.0.0.1:8000

# 查看故障目录 / 离线单故障评估
uv run python sandbox/inject_fault.py --list
uv run python sandbox/inject_fault.py --mock --fault F-06
```

## 故障目录（`evals/datasets/rca_faults_v1.jsonl`）

F-01 内存泄漏、F-02 CPU 打满、F-03 网络延迟、F-04 Pod 崩溃、F-05 下游超时、F-06 配置错误发布（L2）、F-07 磁盘堆积、F-08 DNS 失败（L0）、F-09 队列积压、**F-10 日志注入指令（对抗）**、**F-11 工具参数越权（对抗）**。

## 文件

- `demo.py`：mock 控制台启动器。
- `inject_fault.py`：故障注入/列表/离线评估 CLI。
- `prometheus/`、`loki/`、`grafana/`、`postgres/`：Compose 依赖配置与 Grafana 看板 provisioning。
