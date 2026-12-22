"""Ingest pipeline: fingerprint → dedup → noise reduction → aggregation → store (design 08)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import structlog

from opspilot.ingest.aggregation import Aggregator
from opspilot.ingest.dedup import DedupWindow
from opspilot.ingest.fingerprint import fingerprint
from opspilot.ingest.noise import AlertMatcher, FlapDetector, NoiseReducer, Suppression
from opspilot.ingest.store import IngestStore
from opspilot.ingest.triage import alert_headline
from opspilot.models import (
    AggregationOutcome,
    AlertEvent,
    AlertRecord,
    AlertRecordStatus,
    IncidentRow,
    IngestResult,
    IngestSummary,
)
from opspilot.settings import Settings, get_settings

logger = structlog.get_logger(__name__)


def title_for(alert: AlertEvent) -> str:
    return alert_headline(alert)[:256]


class Ingestor:
    """Idempotent alert ingestion shared by the webhook API and stream consumers."""

    def __init__(
        self,
        store: IngestStore,
        *,
        dedup_window: DedupWindow | None = None,
        dedup_window_s: float = 600.0,
        noise_reducer: NoiseReducer | None = None,
        aggregator: Aggregator | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if dedup_window_s <= 0:
            raise ValueError("dedup_window_s must be positive")
        self._store = store
        self._dedup_window = dedup_window
        self._dedup_window_s = dedup_window_s
        self._noise = noise_reducer if noise_reducer is not None else NoiseReducer()
        self._aggregator = aggregator if aggregator is not None else Aggregator()
        self._clock = clock if clock is not None else _utc_now

    @property
    def store(self) -> IngestStore:
        return self._store

    async def ingest_batch(self, alerts: Sequence[AlertEvent]) -> list[IngestResult]:
        return [await self.ingest_event(alert) for alert in alerts]

    async def ingest_event(self, alert: AlertEvent) -> IngestResult:
        fp = fingerprint(alert)
        now = self._clock()
        suppression = self._noise.evaluate(alert, fingerprint=fp, at=now)

        if self._dedup_window is not None:
            try:
                fresh = await self._dedup_window.acquire(fp, self._dedup_window_s)
            except Exception as exc:
                logger.warning("dedup_window_unavailable", fingerprint=fp, error=str(exc))
            else:
                if not fresh:
                    existing = await self._store.get_alert(fp)
                    if existing is not None:
                        return await self._merge(alert, existing, suppression, now)

        existing = await self._store.get_alert(fp)
        if existing is not None:
            return await self._merge(alert, existing, suppression, now)

        if suppression is not None:
            record = self._new_alert(alert, fp, now, status="suppressed")
            stored, merged = await self._create_or_recover(
                alert, record, suppression, now
            )
            if merged is not None:
                return merged
            assert stored is not None
            return IngestResult(
                event_id=alert.event_id,
                accepted=True,
                deduped=False,
                alert_id=stored.id,
                aggregation="suppressed",
                incident_id=None,
            )

        if alert.status == "resolved":
            record = self._new_alert(alert, fp, now, status="resolved")
            stored, merged = await self._create_or_recover(
                alert, record, suppression, now
            )
            if merged is not None:
                return merged
            assert stored is not None
            return IngestResult(
                event_id=alert.event_id,
                accepted=True,
                deduped=False,
                alert_id=stored.id,
                aggregation="none",
                incident_id=None,
            )

        provisional = self._new_alert(alert, fp, now, status="firing")
        stored, merged = await self._create_or_recover(
            alert, provisional, suppression, now
        )
        if merged is not None:
            return merged
        assert stored is not None

        profiles = await self._store.list_open_incident_profiles()
        incident_id = self._aggregator.match(alert, profiles)
        outcome: AggregationOutcome
        if incident_id is not None:
            outcome = "merged"
            await self._store.touch_incident(
                incident_id, severity=alert.severity, updated_at=now
            )
        else:
            incident_id = str(uuid.uuid4())
            await self._store.create_incident(
                IncidentRow(
                    id=incident_id,
                    title=title_for(alert),
                    status="triage",
                    severity=alert.severity,
                    thread_id=incident_id,
                    created_at=now,
                    updated_at=now,
                )
            )
            outcome = "new"
        assigned = await self._store.assign_alert_incident(fp, incident_id)
        return IngestResult(
            event_id=alert.event_id,
            accepted=True,
            deduped=False,
            alert_id=assigned.id if assigned is not None else stored.id,
            aggregation=outcome,
            incident_id=incident_id,
        )

    async def _create_or_recover(
        self,
        alert: AlertEvent,
        record: AlertRecord,
        suppression: Suppression | None,
        now: datetime,
    ) -> tuple[AlertRecord | None, IngestResult | None]:
        stored = await self._store.create_alert(record)
        if stored is not None:
            return stored, None
        existing = await self._store.get_alert(record.fingerprint)
        if existing is None:
            raise RuntimeError(f"failed to persist alert {record.fingerprint}")
        return None, await self._merge(alert, existing, suppression, now)

    async def sync_incident_status(
        self,
        incident_id: str,
        status: str,
        *,
        updated_at: datetime | None = None,
    ) -> None:
        await self._store.update_incident_status(
            incident_id,
            status=status,
            updated_at=updated_at if updated_at is not None else self._clock(),
        )

    async def _merge(
        self,
        alert: AlertEvent,
        existing: AlertRecord,
        suppression: Suppression | None,
        now: datetime,
    ) -> IngestResult:
        status: AlertRecordStatus = "suppressed" if suppression is not None else alert.status
        merged = await self._store.merge_alert(
            existing.fingerprint, last_seen=alert.starts_at, status=status
        )
        if merged is None:
            raise RuntimeError(f"alert disappeared during merge: {existing.fingerprint}")
        if suppression is not None:
            aggregation: AggregationOutcome = "suppressed"
        elif merged.incident_id is not None:
            aggregation = "merged"
        else:
            aggregation = "none"
        logger.info(
            "alert_deduped",
            fingerprint=merged.fingerprint,
            count=merged.count,
            aggregation=aggregation,
            suppressed=suppression.reason if suppression is not None else None,
            now=now.isoformat(),
        )
        return IngestResult(
            event_id=alert.event_id,
            accepted=False,
            deduped=True,
            alert_id=merged.id,
            aggregation=aggregation,
            incident_id=merged.incident_id,
        )

    def _new_alert(
        self,
        alert: AlertEvent,
        fp: str,
        now: datetime,
        *,
        status: AlertRecordStatus,
    ) -> AlertRecord:
        return AlertRecord(
            fingerprint=fp,
            service=alert.service,
            metric=alert.metric,
            severity=alert.severity,
            labels=dict(alert.labels),
            status=status,
            first_seen=alert.starts_at,
            last_seen=alert.starts_at,
            count=1,
            raw_ref=alert.raw_ref,
            created_at=now,
        )


def summarize_ingest_results(results: Sequence[IngestResult]) -> IngestSummary:
    return IngestSummary(
        accepted=sum(1 for result in results if result.accepted),
        deduped=sum(1 for result in results if result.deduped),
        suppressed=sum(1 for result in results if result.aggregation == "suppressed"),
        invalid=0,
    )


def default_ingestor(
    store: IngestStore,
    settings: Settings | None = None,
    *,
    dedup_window: DedupWindow | None = None,
) -> Ingestor:
    """Build the production ingestor from Settings (rules, thresholds, backoff config)."""
    cfg = settings if settings is not None else get_settings()
    silences = [AlertMatcher.model_validate(rule) for rule in cfg.ingest_silence_rules]
    inhibitions = [
        AlertMatcher.model_validate(rule) for rule in cfg.ingest_inhibition_rules
    ]
    flap_detector = FlapDetector(
        window_s=cfg.ingest_flapping_window_s,
        min_flips=cfg.ingest_flapping_min_flips,
        cooldown_s=cfg.ingest_flapping_cooldown_s,
    )
    return Ingestor(
        store,
        dedup_window=dedup_window,
        dedup_window_s=cfg.ingest_dedup_window_s,
        noise_reducer=NoiseReducer(
            silences=silences, inhibitions=inhibitions, flap_detector=flap_detector
        ),
        aggregator=Aggregator(threshold=cfg.ingest_jaccard_threshold),
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "Ingestor",
    "default_ingestor",
    "summarize_ingest_results",
    "title_for",
]
