"""Idempotent domain schema initialisation shared by API and sweeper."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from opspilot.executor.store import ensure_executions_schema
from opspilot.ingest.store import ensure_ingest_schema
from opspilot.storage.approvals import ensure_approvals_schema
from opspilot.storage.audit import ensure_audit_schema
from opspilot.storage.memory import ensure_memory_schema


class SchemaExecutor(Protocol):
    async def fetch(
        self, sql: str, params: Mapping[str, object]
    ) -> list[Mapping[str, object]]: ...

    async def execute(
        self, sql: str, params: Mapping[str, object] | None = None
    ) -> None: ...


async def ensure_domain_schemas(executor: SchemaExecutor) -> None:
    """Create alerts/incidents/approvals/executions/audit/memory schema objects (idempotent)."""
    await ensure_ingest_schema(executor)
    await ensure_approvals_schema(executor)
    await ensure_executions_schema(executor)
    await ensure_audit_schema(executor)
    await ensure_memory_schema(executor)


__all__ = ["SchemaExecutor", "ensure_domain_schemas"]
