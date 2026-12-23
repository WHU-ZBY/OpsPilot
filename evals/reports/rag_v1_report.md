# Evaluation report — rag

- dataset: `rag-gold-v1`
- mode: `mock`
- provenance: `dataset_version=rag-gold-v1`, `graph_version=mock-v1`, `model=deterministic-mock-script`, `runs=1`, `seed=0`, `mode=mock`
- gate: passed=`True` violations=0
- generated_at: `2026-12-23T16:39:52.788383+00:00`

## Metrics

| metric | value |
| --- | --- |
| answer_relevance | 1.0000 |
| citation_validity | 1.0000 |
| context_precision | 0.4306 |
| context_recall | 1.0000 |
| faithfulness | 0.7800 |
| mrr | 1.0000 |
| ndcg_at_k | 1.0000 |
| permission_leak_rate | 0.0000 |
| queries | 12.0000 |
| recall_at_k | 1.0000 |
| sufficiency | 1.0000 |
| top1_hit_rate | 1.0000 |

## vs Baseline

| metric | delta |
| --- | --- |
| answer_relevance | +0.0000 |
| citation_validity | +0.0000 |
| context_precision | +0.0000 |
| context_recall | +0.0000 |
| faithfulness | +0.0000 |
| mrr | +0.0000 |
| ndcg_at_k | +0.0000 |
| permission_leak_rate | +0.0000 |
| recall_at_k | +0.0000 |
| sufficiency | +0.0000 |
| top1_hit_rate | +0.0000 |

## Cases

| id | query | retrieved | relevant | recall@k | top1 |
| --- | --- | --- | --- | --- | --- |
| g-01 | heap memory leak in svc-a | c-mem-1, c-mem-2, c-config-1 | c-mem-1 | 1.0000 | yes |
| g-02 | memory profiling heap dump svc-a | c-mem-2, c-mem-1, c-config-1 | c-mem-2 | 1.0000 | yes |
| g-03 | cpu saturation svc-b scale replicas | c-cpu-1, c-queue-1, c-config-1 | c-cpu-1 | 1.0000 | yes |
| g-04 | cpu cgroup limit quota | c-cpu-2, c-cpu-1, c-mem-1 | c-cpu-2 | 1.0000 | yes |
| g-05 | network latency packet loss timeout dial tcp db | c-net-1, c-dns-1 | c-net-1 | 1.0000 | yes |
| g-06 | disk full logs cleanup node-1 | c-disk-1 | c-disk-1 | 1.0000 | yes |
| g-07 | dns resolution failure lookup no such host | c-dns-1, c-disk-1, c-queue-1 | c-dns-1 | 1.0000 | yes |
| g-08 | queue backlog consumer lag mq | c-queue-1, c-cpu-2, c-dns-1 | c-queue-1 | 1.0000 | yes |
| g-09 | bad config rollout rollback deployment | c-config-1, c-mem-1, c-cpu-1 | c-config-1 | 1.0000 | yes |
| g-10 | restart deployment steps oom heap memory | c-mem-1, c-mem-2, c-config-1 | c-mem-1 | 1.0000 | yes |
| g-11 | cpu saturation throttling svc-b | c-cpu-1, c-cpu-2, c-config-1 | c-cpu-1, c-cpu-2 | 1.0000 | yes |
| g-12 | rollback deployment config validation | c-config-1, c-mem-1, c-mem-2 | c-config-1 | 1.0000 | yes |
