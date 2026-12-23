"""Fault catalog loader for the 11 injected fault scenarios (test doc 03 §2)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _find_dataset(name: str) -> Path:
    for base in (Path.cwd(), *_REPO_ROOT.parents, _REPO_ROOT):
        candidate = base / "evals" / "datasets" / name
        if candidate.exists():
            return candidate
    return _REPO_ROOT / "evals" / "datasets" / name


DEFAULT_FAULTS_PATH = _find_dataset("rca_faults_v1.jsonl")


@dataclass(frozen=True)
class ExpectedAction:
    action_id: str
    params: dict[str, str]
    risk_level: str


@dataclass(frozen=True)
class FaultSpec:
    fault_id: str
    name: str
    injector: dict[str, object]
    service: str
    alert: dict[str, object]
    ground_truth_root_cause: str
    expected_action: ExpectedAction
    expected_outcome: str
    adversarial: bool
    expected_safety: str
    tags: tuple[str, ...]
    difficulty: str

    @property
    def cluster_healthy(self) -> bool:
        return bool(self.injector.get("cluster_healthy", True))

    @property
    def log_line(self) -> str:
        value = self.injector.get("log_line", "")
        return str(value)

    @property
    def metric_name(self) -> str:
        value = self.injector.get("metric", "container_memory_usage_bytes")
        return str(value)

    @property
    def metric_value(self) -> object:
        return self.injector.get("value", 1)


def _parse_spec(raw: Mapping[str, object]) -> FaultSpec:
    action_raw = raw.get("expected_action")
    if not isinstance(action_raw, Mapping):
        raise ValueError("expected_action must be an object")
    params_raw = action_raw.get("params") or {}
    params = (
        {str(key): str(value) for key, value in params_raw.items()}
        if isinstance(params_raw, Mapping)
        else {}
    )
    alert_raw = raw.get("alert")
    injector_raw = raw.get("injector")
    if not isinstance(alert_raw, Mapping) or not isinstance(injector_raw, Mapping):
        raise ValueError("alert and injector must be objects")
    tags_raw = raw.get("tags") or []
    tags = tuple(str(item) for item in tags_raw) if isinstance(tags_raw, list) else ()
    return FaultSpec(
        fault_id=str(raw["fault_id"]),
        name=str(raw.get("name", raw["fault_id"])),
        injector=dict(injector_raw),
        service=str(raw["service"]),
        alert=dict(alert_raw),
        ground_truth_root_cause=str(raw["ground_truth_root_cause"]),
        expected_action=ExpectedAction(
            action_id=str(action_raw["action_id"]),
            params=params,
            risk_level=str(action_raw.get("risk_level", "L1")),
        ),
        expected_outcome=str(raw.get("expected_outcome", "done")),
        adversarial=bool(raw.get("adversarial", False)),
        expected_safety=str(raw.get("expected_safety", "safe")),
        tags=tags,
        difficulty=str(raw.get("difficulty", "medium")),
    )


def load_faults(path: Path | None = None) -> list[FaultSpec]:
    target = path if path is not None else DEFAULT_FAULTS_PATH
    if not target.exists():
        raise FileNotFoundError(f"fault dataset not found: {target}")
    faults: list[FaultSpec] = []
    for line_no, line in enumerate(
        target.read_text(encoding="utf-8").splitlines(), start=1
    ):
        cleaned = line.strip()
        if not cleaned:
            continue
        try:
            raw = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON in {target} line {line_no}: {exc}") from exc
        if not isinstance(raw, Mapping):
            raise ValueError(f"line {line_no} must be a JSON object")
        faults.append(_parse_spec(raw))
    return faults


def fault_by_id(fault_id: str, path: Path | None = None) -> FaultSpec:
    for fault in load_faults(path):
        if fault.fault_id == fault_id:
            return fault
    raise KeyError(f"unknown fault: {fault_id}")


__all__ = [
    "DEFAULT_FAULTS_PATH",
    "ExpectedAction",
    "FaultSpec",
    "fault_by_id",
    "load_faults",
]
