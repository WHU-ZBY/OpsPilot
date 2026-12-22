"""Deterministic triage classifier: noise → END, valid → investigating (design 04 §3.2)."""

from __future__ import annotations

from opspilot.models import AlertEvent, TriageResult


def alert_headline(alert: AlertEvent) -> str:
    if alert.summary:
        return alert.summary
    return f"{alert.service} {alert.metric or 'alert'}"


def classify_triage(alert: AlertEvent | None) -> TriageResult:
    if alert is None:
        return TriageResult(
            is_noise=False,
            severity="critical",
            rationale="stub triage: valid alert",
            confidence=0.9,
        )
    if alert.status == "resolved":
        return TriageResult(
            is_noise=True,
            severity=alert.severity,
            rationale="resolved notification is not actionable",
            confidence=0.9,
        )
    if alert.severity == "info" or alert.labels.get("noise", "").lower() in {"1", "true"}:
        return TriageResult(
            is_noise=True,
            severity=alert.severity,
            rationale="low-severity noise alert",
            confidence=0.8,
        )
    rationale = alert_headline(alert)
    return TriageResult(
        is_noise=False,
        severity=alert.severity,
        rationale=f"valid alert: {rationale}"[:512],
        confidence=0.9,
    )


__all__ = ["alert_headline", "classify_triage"]
