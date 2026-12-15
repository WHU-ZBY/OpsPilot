"""Topology read-only adapter; MVP in-memory fake behind TopologySource Protocol."""

from __future__ import annotations

from collections.abc import Mapping, Sequence


class InMemoryTopology:
    """Implements TopologySource from a static service dependency map."""

    def __init__(self, dependencies: Mapping[str, Sequence[str]] | None = None) -> None:
        self._dependencies: dict[str, list[str]] = {
            service: list(deps) for service, deps in (dependencies or {}).items()
        }

    async def lookup(self, service: str) -> dict[str, object]:
        dependencies = list(self._dependencies.get(service, []))
        dependents = sorted(
            other for other, deps in self._dependencies.items() if service in deps
        )
        return {
            "service": service,
            "dependencies": dependencies,
            "dependents": dependents,
        }
