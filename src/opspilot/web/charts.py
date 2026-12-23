"""Server-rendered chart geometry (design 13 §4.1/§4.7).

Charts are plain SVG/HTML built from pre-computed coordinates so pages need no
charting library and stay usable without JavaScript.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

TREND_WIDTH = 640
TREND_HEIGHT = 220
_PAD_LEFT = 44
_PAD_RIGHT = 16
_PAD_TOP = 18
_PAD_BOTTOM = 30
_TONE_BY_STATUS = {
    "succeeded": "ok",
    "failed": "critical",
    "rolled_back": "violet",
    "skipped": "muted",
    "recovered": "ok",
    "unknown": "muted",
}


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _nice_ceiling(value: float) -> float:
    if value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    scale = float(10**exponent)
    fraction = value / scale
    for step in (1.0, 2.0, 5.0, 10.0):
        if fraction <= step:
            return float(step * scale)
    return float(10.0 * scale)


def _bucket_label(ts: object, interval: str) -> str:
    parsed = _parse_ts(ts)
    if parsed is None:
        return ""
    if interval in {"1d"}:
        return parsed.astimezone(UTC).strftime("%m-%d")
    return parsed.astimezone(UTC).strftime("%H:%M")


def trend_chart(
    buckets: Sequence[object],
    *,
    interval: str,
) -> dict[str, Any] | None:
    rows: list[tuple[str, float]] = []
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        raw_count = bucket.get("count")
        count = float(raw_count) if isinstance(raw_count, int | float) else 0.0
        rows.append((_bucket_label(bucket.get("ts"), interval), count))
    if not rows:
        return None
    peak = max(count for _, count in rows)
    ceiling = _nice_ceiling(peak)
    plot_w = TREND_WIDTH - _PAD_LEFT - _PAD_RIGHT
    plot_h = TREND_HEIGHT - _PAD_TOP - _PAD_BOTTOM
    baseline = _PAD_TOP + plot_h
    total = len(rows)
    points: list[dict[str, Any]] = []
    for index, (label, count) in enumerate(rows):
        ratio = index / (total - 1) if total > 1 else 0.5
        x = _PAD_LEFT + plot_w * ratio
        y = _PAD_TOP + plot_h * (1.0 - (count / ceiling))
        points.append(
            {
                "x": round(x, 1),
                "y": round(y, 1),
                "label": label,
                "value": int(count) if count.is_integer() else count,
            }
        )
    line_path = " ".join(
        f"{'M' if index == 0 else 'L'} {point['x']} {point['y']}"
        for index, point in enumerate(points)
    )
    area_path = (
        f"{line_path} L {points[-1]['x']} {baseline} L {points[0]['x']} {baseline} Z"
    )
    tick_values = sorted({0.0, round(ceiling / 2), ceiling})
    y_ticks = [
        {
            "y": round(_PAD_TOP + plot_h * (1.0 - (value / ceiling)), 1),
            "label": int(value) if float(value).is_integer() else value,
        }
        for value in tick_values
    ]
    label_indexes = sorted({0, total // 2, total - 1})
    x_labels = [
        {
            "x": points[index]["x"],
            "label": points[index]["label"],
            "anchor": "start" if index == 0 and total > 1 else (
                "end" if index == total - 1 and total > 1 else "middle"
            ),
        }
        for index in label_indexes
    ]
    return {
        "width": TREND_WIDTH,
        "height": TREND_HEIGHT,
        "baseline": baseline,
        "plot_left": _PAD_LEFT,
        "plot_right": TREND_WIDTH - _PAD_RIGHT,
        "points": points,
        "line_path": line_path,
        "area_path": area_path,
        "y_ticks": y_ticks,
        "x_labels": x_labels,
        "total": int(sum(count for _, count in rows)),
        "peak": int(peak) if peak.is_integer() else peak,
    }


def bar_rows(
    items: Sequence[tuple[str, object]],
    *,
    tone: str = "accent",
) -> list[dict[str, Any]]:
    rows: list[tuple[str, int]] = []
    for label, raw in items:
        try:
            value = int(float(str(raw)))
        except (TypeError, ValueError):
            value = 0
        rows.append((label, value))
    peak = max((value for _, value in rows), default=0)
    result: list[dict[str, Any]] = []
    for label, value in rows:
        width = round((value / peak) * 100) if peak > 0 else 0
        result.append(
            {
                "label": label,
                "value": value,
                "width": max(width, 2) if value else 0,
                "tone": tone,
            }
        )
    return result


def severity_rows(alerts_by_severity: dict[str, Any]) -> list[dict[str, Any]]:
    items = [
        ("critical", alerts_by_severity.get("critical", 0)),
        ("warning", alerts_by_severity.get("warning", 0)),
        ("info", alerts_by_severity.get("info", 0)),
    ]
    rows = bar_rows(items, tone="severity")
    for row in rows:
        row["tone"] = row["label"]
    return rows


def execution_rows(execution_results: dict[str, Any]) -> list[dict[str, Any]]:
    order = ["succeeded", "failed", "rolled_back", "skipped"]
    labels = {
        "succeeded": "成功",
        "failed": "失败",
        "rolled_back": "已回滚",
        "skipped": "已跳过",
    }
    keys = [key for key in order if key in execution_results] + [
        key for key in execution_results if key not in order
    ]
    rows: list[dict[str, Any]] = []
    for key in keys:
        value = execution_results.get(key, 0)
        rows.append(
            {
                "key": key,
                "label": labels.get(key, key),
                "value": int(float(str(value))) if str(value) else 0,
                "tone": _TONE_BY_STATUS.get(key, "muted"),
            }
        )
    peak = max((row["value"] for row in rows), default=0)
    for row in rows:
        row["width"] = (
            max(round(row["value"] / peak * 100), 2)
            if peak > 0 and row["value"]
            else 0
        )
    return rows


def service_rows(top_services: Sequence[object]) -> list[dict[str, Any]]:
    items: list[tuple[str, object]] = []
    for entry in top_services:
        if isinstance(entry, dict):
            items.append((str(entry.get("service", "—")), entry.get("count", 0)))
    return bar_rows(items, tone="accent")


__all__ = [
    "bar_rows",
    "execution_rows",
    "service_rows",
    "severity_rows",
    "trend_chart",
]
