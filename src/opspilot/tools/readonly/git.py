"""Git change-history read-only adapter; MVP in-memory fake behind GitSource Protocol."""

from __future__ import annotations

from collections.abc import Mapping, Sequence


class StaticGitHistory:
    """Implements GitSource from a static service change list."""

    def __init__(
        self,
        changes: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    ) -> None:
        self._changes: dict[str, list[dict[str, object]]] = {
            service: [dict(item) for item in items]
            for service, items in (changes or {}).items()
        }

    async def recent_changes(self, service: str, limit: int = 5) -> dict[str, object]:
        changes = self._changes.get(service, [])[:limit]
        return {"service": service, "changes": list(changes)}
