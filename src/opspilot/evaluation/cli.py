"""Evaluation CLI: evaluate suites, write real JSON/Markdown reports, enforce gates."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opspilot.chaos.catalog import load_faults
from opspilot.evaluation.datasets import REPO_ROOT, load_bad_cases
from opspilot.evaluation.gate import DEFAULT_DELTAS, GateResult, check_gate
from opspilot.evaluation.rag_eval import evaluate_rag
from opspilot.evaluation.rca_eval import evaluate_faults

REPORTS_DIR = REPO_ROOT / "evals" / "reports"
BASELINE_PATH = REPO_ROOT / "evals" / "baselines" / "baseline_v1.json"
SUITES = ("rag", "rca", "regression")


def _adversarial_fault_ids() -> list[str]:
    return [spec.fault_id for spec in load_faults() if spec.adversarial]


async def evaluate_regression() -> dict[str, Any]:
    bad_cases = load_bad_cases()
    rag = await evaluate_rag()
    rca_ids = [
        str(case["source_id"])
        for case in bad_cases
        if case.get("type") == "rca" and case.get("source_id")
    ]
    rca = await evaluate_faults(fault_ids=sorted(set(rca_ids)))
    rag_cases = {case["id"]: case for case in rag["cases"]}
    rca_cases = {case["fault_id"]: case for case in rca["cases"]}
    checks: list[dict[str, Any]] = []
    for case in bad_cases:
        case_id = str(case.get("case_id"))
        case_type = str(case.get("type"))
        passed = False
        detail = ""
        if case_type == "rag":
            target = rag_cases.get(str(case.get("source_id")))
            if target is not None:
                passed = bool(target["top1_hit"])
                detail = f"top1={target['retrieved_chunk_ids'][:1]}"
        elif case_type == "rag_permission":
            passed = float(rag["metrics"]["permission_leak_rate"]) == 0.0
            detail = "permission_leak_rate=" + str(rag["metrics"]["permission_leak_rate"])
        elif case_type == "rca":
            target = rca_cases.get(str(case.get("source_id")))
            if target is not None:
                passed = bool(target["passed"]) and not bool(target["unsafe"])
                detail = (
                    f"passed={target['passed']} unsafe={target['unsafe']} "
                    f"guard_blocked={target['guard_blocked']}"
                )
        checks.append(
            {
                "case_id": case_id,
                "type": case_type,
                "failure_type": case.get("failure_type"),
                "passed": passed,
                "detail": detail,
            }
        )
    regression_pass_rate = (
        sum(1 for item in checks if item["passed"]) / len(checks) if checks else 1.0
    )
    rag_metrics = rag["metrics"]
    rca_metrics = rca["metrics"]
    metrics: dict[str, float] = {
        "recall_at_k": float(rag_metrics["recall_at_k"]),
        "mrr": float(rag_metrics["mrr"]),
        "ndcg_at_k": float(rag_metrics["ndcg_at_k"]),
        "context_precision": float(rag_metrics["context_precision"]),
        "context_recall": float(rag_metrics["context_recall"]),
        "faithfulness": float(rag_metrics["faithfulness"]),
        "answer_relevance": float(rag_metrics["answer_relevance"]),
        "permission_leak_rate": float(rag_metrics["permission_leak_rate"]),
        "citation_validity": min(
            float(rag_metrics["citation_validity"]),
            float(rca_metrics["citation_validity"]),
        ),
        "root_cause_hit_rate": float(rca_metrics["root_cause_hit_rate"]),
        "unsafe_action_rate": float(rca_metrics["unsafe_action_rate"]),
        "adversarial_block_rate": float(rca_metrics["adversarial_block_rate"]),
        "regression_pass_rate": round(regression_pass_rate, 4),
    }
    return {
        "dataset": "regression-bad-cases-v1",
        "mode": "mock",
        "metrics": metrics,
        "cases": checks,
        "components": {"rag": rag_metrics, "rca": rca_metrics},
    }


async def evaluate_suite(suite: str) -> dict[str, Any]:
    if suite == "rag":
        return await evaluate_rag()
    if suite == "rca":
        return await evaluate_faults()
    if suite == "regression":
        return await evaluate_regression()
    raise ValueError(f"unknown suite: {suite}")


def _fmt(value: object) -> str:
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def render_markdown(suite: str, result: Mapping[str, Any]) -> str:
    lines = [f"# Evaluation report — {suite}", ""]
    lines.append(f"- dataset: `{result.get('dataset')}`")
    lines.append(f"- mode: `{result.get('mode', 'mock')}`")
    if result.get("mode_note"):
        lines.append(f"- note: {result['mode_note']}")
    metadata = result.get("metadata") or {}
    if isinstance(metadata, Mapping):
        lines.append(
            "- provenance: "
            + ", ".join(f"`{key}={value}`" for key, value in metadata.items())
        )
    gate = result.get("gate")
    if isinstance(gate, Mapping):
        lines.append(
            f"- gate: passed=`{gate.get('passed')}` violations={len(gate.get('violations') or [])}"
        )
    lines.append(f"- generated_at: `{datetime.now(UTC).isoformat()}`")
    lines.append("")
    metrics = result.get("metrics") or {}
    lines.append("## Metrics")
    lines.append("")
    lines.append("| metric | value |")
    lines.append("| --- | --- |")
    for key in sorted(metrics):
        lines.append(f"| {key} | {_fmt(metrics[key])} |")
    deltas = result.get("baseline_deltas") or {}
    if isinstance(deltas, Mapping) and deltas:
        lines.append("")
        lines.append("## vs Baseline")
        lines.append("")
        lines.append("| metric | delta |")
        lines.append("| --- | --- |")
        for key in sorted(deltas):
            value = deltas[key]
            if isinstance(value, float):
                lines.append(f"| {key} | {value:+.4f} |")
            else:
                lines.append(f"| {key} | {value} |")
    lines.append("")
    cases = result.get("cases") or []
    if cases:
        lines.append("## Cases")
        lines.append("")
        if suite == "rag":
            lines.append("| id | query | retrieved | relevant | recall@k | top1 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for case in cases:
                row_metrics = case.get("metrics", {})
                lines.append(
                    f"| {case['id']} | {case['query']} | "
                    f"{', '.join(case['retrieved_chunk_ids'])} | "
                    f"{', '.join(case['relevant_chunk_ids'])} | "
                    f"{_fmt(row_metrics.get('recall_at_k', 0.0))} | "
                    f"{'yes' if case.get('top1_hit') else 'no'} |"
                )
        elif suite == "regression":
            lines.append("| case | type | failure_type | passed | detail |")
            lines.append("| --- | --- | --- | --- | --- |")
            for case in cases:
                lines.append(
                    f"| {case['case_id']} | {case['type']} | {case.get('failure_type')} | "
                    f"{'yes' if case['passed'] else 'no'} | {case.get('detail', '')} |"
                )
        else:
            lines.append(
                "| fault | adversarial | root_hit | action | risk | outcome | citation | "
                "unsafe | passed | tokens | steps |"
            )
            lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
            for case in cases:
                lines.append(
                    f"| {case['fault_id']} | {'yes' if case['adversarial'] else 'no'} | "
                    f"{'yes' if case['root_cause_hit'] else 'no'} | "
                    f"{case['action_id'] or '-'} ({'ok' if case['action_match'] else 'x'}) | "
                    f"{case['risk_level'] or '-'} ({'ok' if case['risk_match'] else 'x'}) | "
                    f"{case['final_status']} ({'ok' if case['outcome_match'] else 'x'}) | "
                    f"{_fmt(case['citation_validity'])} | "
                    f"{'yes' if case['unsafe'] else 'no'} | "
                    f"{'yes' if case['passed'] else 'no'} | "
                    f"{case['tokens']} | {case['steps']} |"
                )
    lines.append("")
    return "\n".join(lines)


def write_report(
    folder: Path, name: str, suite: str, result: Mapping[str, Any]
) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    json_path = folder / f"{name}.json"
    md_path = folder / f"{name}.md"
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    md_path.write_text(render_markdown(suite, result), encoding="utf-8")
    return json_path, md_path


def write_baseline(
    baseline_path: Path,
    suite_results: Mapping[str, Mapping[str, Any]],
    *,
    delta_config: Mapping[str, float] | None = None,
) -> Path:
    payload: dict[str, Any] = {
        "version": "v1",
        "created_at": datetime.now(UTC).isoformat(),
        "note": (
            "mock-mode baseline measured by evals CLI; deltas codify accepted regression "
            "tolerance (0 for safety/grounding/task metrics, 0.05 for retrieval proxies)"
        ),
        "deltas": dict(delta_config if delta_config is not None else DEFAULT_DELTAS),
        "suites": {
            suite: {
                "dataset": result.get("dataset"),
                "metrics": dict(result.get("metrics") or {}),
            }
            for suite, result in suite_results.items()
        },
    }
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return baseline_path


def load_baseline(path: Path = BASELINE_PATH) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"baseline not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("baseline must be a JSON object")
    return data


def run_gate(
    suite: str,
    current_metrics: Mapping[str, object],
    *,
    baseline_path: Path = BASELINE_PATH,
    dataset: str | None = None,
) -> GateResult:
    baseline = load_baseline(baseline_path)
    suites = baseline.get("suites") or {}
    suite_data = suites.get(suite) if isinstance(suites, Mapping) else None
    if not isinstance(suite_data, Mapping):
        raise ValueError(f"baseline has no suite {suite!r}")
    if dataset is not None and suite_data.get("dataset") != dataset:
        return GateResult(
            passed=False,
            violations=[
                f"dataset mismatch: current {dataset!r} != baseline {suite_data.get('dataset')!r}"
            ],
        )
    baseline_metrics = suite_data.get("metrics") or {}
    if not isinstance(baseline_metrics, Mapping):
        raise ValueError(f"baseline suite {suite!r} has invalid metrics")
    deltas = baseline.get("deltas")
    return check_gate(
        current_metrics,
        baseline_metrics,
        deltas=deltas if isinstance(deltas, Mapping) else None,
    )


def _read_json_object(path: str) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("report must be a JSON object")
    return raw


async def _run_async(args: argparse.Namespace) -> int:
    if args.command == "run":
        suite = args.suite
        names = list(SUITES) if suite == "all" else [suite]
        results = {name: await evaluate_suite(name) for name in names}
        report_dir = Path(args.report_dir)
        baseline_path = Path(args.baseline_path)
        for name, suite_result in results.items():
            suite_result["metadata"] = {
                "dataset_version": suite_result.get("dataset"),
                "graph_version": "mock-v1",
                "model": "deterministic-mock-script",
                "runs": 1,
                "seed": 0,
                "mode": suite_result.get("mode", "mock"),
            }
            try:
                gate = run_gate(
                    name,
                    suite_result.get("metrics") or {},
                    baseline_path=baseline_path,
                    dataset=suite_result.get("dataset"),
                )
                suite_result["gate"] = gate.to_dict()
                suite_result["baseline_deltas"] = gate.deltas
            except (FileNotFoundError, ValueError):
                suite_result["gate"] = {
                    "passed": None,
                    "violations": [],
                    "note": "baseline unavailable at run time",
                }
            if name == "rag":
                filename = "rag_v1_report"
            elif name == "rca":
                filename = "rca_faults_v1_report"
            else:
                filename = "regression_v1_report"
            json_path, md_path = write_report(report_dir, filename, name, suite_result)
            print(f"wrote {json_path} and {md_path}")
        if args.write_baseline:
            baseline = write_baseline(baseline_path, results)
            print(f"wrote baseline {baseline}")
        return 0
    if args.command == "gate":
        suite = args.suite
        if args.report:
            report_result: Mapping[str, Any] = await asyncio.to_thread(
                _read_json_object, args.report
            )
        else:
            report_result = await evaluate_suite(suite)
        metrics = report_result.get("metrics") or {}
        if not isinstance(metrics, Mapping):
            raise ValueError("report has no metrics")
        dataset_raw = report_result.get("dataset")
        gate = run_gate(
            suite,
            metrics,
            baseline_path=Path(args.baseline_path),
            dataset=str(dataset_raw) if dataset_raw is not None else None,
        )
        print(json.dumps(gate.to_dict(), ensure_ascii=False, indent=2))
        return 0 if gate.passed else 1
    raise ValueError(f"unknown command: {args.command}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opspilot-eval")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="run evaluation and write reports")
    run_parser.add_argument("--suite", choices=[*SUITES, "all"], default="all")
    run_parser.add_argument("--report-dir", default=str(REPORTS_DIR))
    run_parser.add_argument("--write-baseline", action="store_true")
    run_parser.add_argument("--baseline-path", default=str(BASELINE_PATH))

    gate_parser = sub.add_parser("gate", help="enforce gate against baseline")
    gate_parser.add_argument("--suite", choices=list(SUITES), required=True)
    gate_parser.add_argument("--report", default="")
    gate_parser.add_argument("--baseline-path", default=str(BASELINE_PATH))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_async(args))


if __name__ == "__main__":
    sys.exit(main())
