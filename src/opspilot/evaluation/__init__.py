"""Evaluation harness: RAG golden metrics, injected-fault RCA runs and CI gates."""

from opspilot.evaluation.gate import GateResult, check_gate
from opspilot.evaluation.rag_eval import evaluate_rag
from opspilot.evaluation.rca_eval import evaluate_fault, evaluate_faults

__all__ = [
    "GateResult",
    "check_gate",
    "evaluate_fault",
    "evaluate_faults",
    "evaluate_rag",
]
