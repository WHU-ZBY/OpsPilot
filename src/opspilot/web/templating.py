"""Jinja2 template setup and display filters for the console (design 13)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from fastapi.templating import Jinja2Templates

from opspilot.web.paths import TEMPLATES_DIR


def _parse_dt(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def format_dt(value: object, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    parsed = _parse_dt(value)
    if parsed is None:
        return "—" if value in (None, "") else str(value)
    return f"{parsed.astimezone(UTC).strftime(fmt)} UTC"


def format_duration(value: object) -> str:
    try:
        total = int(float(str(value)))
    except (TypeError, ValueError):
        return "—"
    if total < 0:
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def format_countdown(value: object) -> str:
    try:
        total = max(0, int(float(str(value))))
    except (TypeError, ValueError):
        return "—"
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_percent(value: object) -> str:
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return "—"
    return f"{number * 100:.0f}%"


def short_id(value: object) -> str:
    text = str(value or "")
    return text[:8] if len(text) > 8 else text


def pretty_json(value: object) -> str:
    if value is None:
        return "—"
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    except TypeError:
        return str(value)


def iso_dt(value: object) -> str:
    parsed = _parse_dt(value)
    if parsed is None:
        return ""
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def create_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    env: Any = templates.env
    env.filters["dt"] = format_dt
    env.filters["duration"] = format_duration
    env.filters["countdown"] = format_countdown
    env.filters["percent"] = format_percent
    env.filters["short_id"] = short_id
    env.filters["json_pretty"] = pretty_json
    env.filters["iso_dt"] = iso_dt
    env.globals["has_role"] = has_role
    return templates


def has_role(user: object, *roles: str) -> bool:
    user_roles = getattr(user, "roles", None)
    if user_roles is None:
        return False
    return bool(set(user_roles) & set(roles))


__all__ = [
    "create_templates",
    "format_countdown",
    "format_dt",
    "format_duration",
    "format_percent",
    "has_role",
    "short_id",
]
