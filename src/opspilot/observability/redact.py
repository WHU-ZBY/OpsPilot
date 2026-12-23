"""PII/secret redaction for traces and exporter payloads (design 12 §7.2)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "refresh_token",
        "password",
        "passwd",
        "secret",
        "dsn",
        "database_url",
        "checkpoint_database_url",
        "redis_url",
        "cookie",
        "set_cookie",
        "reauth_token",
    }
)
_SENSITIVE_SUFFIXES = (
    "_api_key",
    "_secret_key",
    "_secret",
    "_password",
    "_passwd",
    "_token",
    "_authorization",
    "_dsn",
    "_cookie",
)


def _email_hash(match: re.Match[str]) -> str:
    value = match.group(0)
    digest = hashlib.sha256(value.lower().encode("utf-8")).hexdigest()[:8]
    return f"email#{digest}"


_TEXT_RULES: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = (
    (
        re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+"),
        lambda _match: f"Bearer {REDACTED}",
    ),
    (
        re.compile(r"\b(?:oc_|sk-|ghp_|gho_|xoxb-)[A-Za-z0-9_\-]{6,}"),
        lambda _match: REDACTED,
    ),
    (
        re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^:/\s]+):([^@\s]+)@"),
        lambda match: f"{match.group(1)}:{REDACTED}@",
    ),
    (
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
        _email_hash,
    ),
    (re.compile(r"(?<!\d)\+?\d{11,13}(?!\d)"), lambda _match: ""),
)


def _is_sensitive_key(key: object) -> bool:
    normalized = str(key).lower().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or normalized.endswith(_SENSITIVE_SUFFIXES)


class Redactor:
    """Recursively strips credentials and hashes high-cardinality PII."""

    def redact_text(self, text: str) -> str:
        result = text
        for pattern, replacement in _TEXT_RULES:
            result = pattern.sub(replacement, result)
        return result

    def redact(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, Mapping):
            return {
                key: (REDACTED if _is_sensitive_key(key) else self.redact(item))
                for key, item in value.items()
            }
        if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
            return [self.redact(item) for item in value]
        return value


__all__ = ["REDACTED", "Redactor"]
