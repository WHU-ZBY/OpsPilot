"""Loki read-only adapter (native HTTP tool, replayable via respx)."""

from __future__ import annotations

from typing import Any

import httpx

from opspilot.tools.spec import ToolExecutionError


class LokiAdapter:
    """Implements LogsSource over the Loki HTTP query API."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._client = client

    async def query_range(
        self,
        query: str,
        start: str,
        end: str,
        limit: int = 100,
    ) -> dict[str, object]:
        params = {"query": query, "start": start, "end": end, "limit": str(limit)}
        url = f"{self._base_url}/loki/api/v1/query_range"
        try:
            if self._client is not None:
                response = await self._client.get(url, params=params, timeout=self._timeout_s)
            else:
                async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                    response = await client.get(url, params=params)
            response.raise_for_status()
            data: Any = response.json()
        except httpx.HTTPError as exc:
            raise ToolExecutionError(f"loki query failed: {exc}") from exc
        except ValueError as exc:
            raise ToolExecutionError(f"loki returned invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ToolExecutionError("loki response is not an object")
        return {str(key): value for key, value in data.items()}
