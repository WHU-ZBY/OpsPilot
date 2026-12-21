"""SLA sweeper: scans ``approvals.next_check_at`` and escalates/expires (design 11 §8.2)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import structlog

from opspilot.approvals import (
    ApprovalService,
    DecisionResumer,
    EventPublisher,
    SlaPolicy,
    approval_updated_event,
)
from opspilot.auditor import default_auditor
from opspilot.graph.builder import compile_graph
from opspilot.models import ApprovalDecision
from opspilot.settings import Settings, get_settings
from opspilot.storage.approvals import (
    ApprovalRecord,
    ApprovalStore,
    PostgresApprovalStore,
)
from opspilot.storage.checkpoint import open_postgres_checkpointer
from opspilot.storage.schema import ensure_domain_schemas
from opspilot.storage.sql import AsyncpgSqlExecutor

logger = structlog.get_logger(__name__)

SweepAction = Literal["escalated", "expired"]
Clock = Callable[[], datetime]


@dataclass(frozen=True)
class SweepOutcome:
    approval_id: str
    action: SweepAction
    record: ApprovalRecord


class Sweeper:
    """Single-purpose SLA scanner; conditional updates keep it idempotent across instances."""

    def __init__(
        self,
        store: ApprovalStore,
        resumer: DecisionResumer,
        *,
        policy: SlaPolicy | None = None,
        publisher: EventPublisher | None = None,
        clock: Clock | None = None,
        batch_limit: int = 100,
    ) -> None:
        self._store = store
        self._resumer = resumer
        self._policy = policy if policy is not None else SlaPolicy()
        self._publisher = publisher
        self._clock = clock if clock is not None else _utc_now
        self._batch_limit = batch_limit

    async def scan_once(self, now: datetime | None = None) -> list[SweepOutcome]:
        current = now if now is not None else self._clock()
        due = await self._store.list_due(current, limit=self._batch_limit)
        outcomes: list[SweepOutcome] = []
        for record in due:
            if record.risk_level == "L1":
                outcome = await self._escalate_l1(record, current)
            elif record.risk_level == "L2":
                outcome = await self._expire_l2(record, current)
            else:
                continue
            if outcome is not None:
                outcomes.append(outcome)
        return outcomes

    async def _escalate_l1(
        self, record: ApprovalRecord, now: datetime
    ) -> SweepOutcome | None:
        new_deadline = now + timedelta(seconds=self._policy.l2_seconds)
        updated = await self._store.upgrade_risk(
            record.id,
            expected_version=record.version,
            risk_level="L2",
            sla_deadline=new_deadline,
            next_check_at=new_deadline,
        )
        if updated is None:
            return None
        self._emit("approval.updated", approval_updated_event(updated, now=now))
        logger.info(
            "approval_sla_escalated",
            approval_id=updated.id,
            incident_id=updated.incident_id,
            version=updated.version,
        )
        return SweepOutcome(approval_id=updated.id, action="escalated", record=updated)

    async def _expire_l2(self, record: ApprovalRecord, now: datetime) -> SweepOutcome | None:
        updated = await self._store.expire(
            record.id,
            expected_version=record.version,
            decided_by="sweeper",
            decided_at=now,
        )
        if updated is None:
            return None
        await self._resumer.resume(
            updated.incident_id,
            ApprovalDecision(action="escalate", by="sweeper", ts=now),
        )
        self._emit("approval.updated", approval_updated_event(updated, now=now))
        logger.warning(
            "approval_sla_expired",
            approval_id=updated.id,
            incident_id=updated.incident_id,
            version=updated.version,
        )
        return SweepOutcome(approval_id=updated.id, action="expired", record=updated)

    def _emit(self, event: str, data: dict[str, object]) -> None:
        if self._publisher is not None:
            self._publisher(event, data)


async def sweep_forever(
    sweeper: Sweeper,
    *,
    interval_s: float,
    max_cycles: int | None = None,
) -> None:
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        try:
            outcomes = await sweeper.scan_once()
        except Exception as exc:  # keep the sweeper process alive on transient errors
            logger.error("sla_sweep_failed", error=str(exc))
        else:
            if outcomes:
                logger.info(
                    "sla_sweep",
                    count=len(outcomes),
                    actions=[outcome.action for outcome in outcomes],
                )
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        await asyncio.sleep(interval_s)


@asynccontextmanager
async def _open_sweeper(settings: Settings) -> AsyncIterator[Sweeper]:
    executor = AsyncpgSqlExecutor(settings.database_url)
    await ensure_domain_schemas(executor)
    store = PostgresApprovalStore(executor)
    auditor = default_auditor(settings)
    policy = SlaPolicy.from_settings(settings)
    async with open_postgres_checkpointer(
        settings.checkpoint_database_url,
        schema=settings.checkpoint_schema,
        min_size=settings.checkpoint_pool_min_size,
        max_size=settings.checkpoint_pool_max_size,
    ) as saver:
        graph = compile_graph(checkpointer=saver)
        service = ApprovalService(
            store, graph=graph, policy=policy, auditor=auditor
        )
        yield Sweeper(
            store,
            service,
            policy=policy,
            batch_limit=settings.sweeper_batch_limit,
        )


async def run_sweeper_once(
    settings: Settings | None = None, *, now: datetime | None = None
) -> list[SweepOutcome]:
    cfg = settings if settings is not None else get_settings()
    async with _open_sweeper(cfg) as sweeper:
        return await sweeper.scan_once(now)


async def _run(settings: Settings | None = None) -> None:
    cfg = settings if settings is not None else get_settings()
    async with _open_sweeper(cfg) as sweeper:
        await sweep_forever(sweeper, interval_s=cfg.sweeper_interval_s)


def main() -> None:
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    asyncio.run(_run(), loop_factory=loop_factory)


def _utc_now() -> datetime:
    return datetime.now(UTC)


if __name__ == "__main__":
    main()
