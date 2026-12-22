"""Opaque cursor pagination helpers (interface 00 §5)."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Sequence

from opspilot.api.errors import ApiError

MAX_LIMIT = 200


def encode_cursor(offset: int) -> str:
    payload = json.dumps({"offset": offset}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if cursor is None or cursor == "":
        return 0
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        decoded = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        offset = decoded.get("offset", 0)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise ApiError(400, "ERR_INVALID", "invalid cursor") from exc
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ApiError(400, "ERR_INVALID", "invalid cursor")
    return offset


def paginate[T](
    items: Sequence[T],
    *,
    limit: int = 50,
    cursor: str | None = None,
) -> tuple[list[T], str | None]:
    if limit < 1 or limit > MAX_LIMIT:
        raise ApiError(400, "ERR_INVALID", f"limit must be within 1..{MAX_LIMIT}")
    offset = decode_cursor(cursor)
    page = list(items[offset : offset + limit])
    next_offset = offset + limit
    next_cursor = encode_cursor(next_offset) if next_offset < len(items) else None
    return page, next_cursor


__all__ = ["MAX_LIMIT", "decode_cursor", "encode_cursor", "paginate"]
