"""Stable alert fingerprints over service, metric, severity and key dimensions (design 08 §7.3)."""

from __future__ import annotations

import hashlib

from opspilot.models import AlertEvent

KEY_LABEL_KEYS: frozenset[str] = frozenset(
    {
        "namespace",
        "pod",
        "instance",
        "node",
        "cluster",
        "env",
        "region",
        "zone",
        "az",
        "availability_zone",
        "host",
        "hostname",
        "device",
        "disk",
        "mountpoint",
        "interface",
        "ip",
        "ip_address",
        "container",
        "job",
        "workload",
        "deployment",
        "replicaset",
        "statefulset",
        "daemon",
        "tenant",
        "project",
    }
)


def fingerprint(alert: AlertEvent) -> str:
    """Return the dedup key; an explicit ``alert.fingerprint`` always wins."""
    if alert.fingerprint:
        return alert.fingerprint
    parts = [
        f"source={alert.source}",
        f"service={alert.service}",
        f"metric={alert.metric or ''}",
        f"severity={alert.severity}",
    ]
    for key in sorted(alert.labels, key=str.lower):
        normalized = key.lower()
        if normalized in KEY_LABEL_KEYS:
            parts.append(f"{normalized}={alert.labels[key]}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


__all__ = ["KEY_LABEL_KEYS", "fingerprint"]
