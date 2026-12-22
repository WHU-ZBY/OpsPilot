"""Alert ingest: fingerprint, dedup, noise reduction, aggregation and streams (design 08)."""

from opspilot.ingest.aggregation import (
    Aggregator,
    IncidentProfile,
    alert_tokens,
    jaccard,
    tokens_for,
)
from opspilot.ingest.dedup import (
    DedupWindow,
    InMemoryDedupWindow,
    RedisDedupWindow,
)
from opspilot.ingest.fingerprint import KEY_LABEL_KEYS, fingerprint
from opspilot.ingest.noise import (
    AlertMatcher,
    FlapDetector,
    NoiseReducer,
    Suppression,
    SuppressionReason,
)
from opspilot.ingest.pipeline import (
    Ingestor,
    default_ingestor,
    summarize_ingest_results,
    title_for,
)
from opspilot.ingest.store import (
    IngestStore,
    InMemoryIngestStore,
    PostgresIngestStore,
    ensure_ingest_schema,
)
from opspilot.ingest.streams import (
    ALERTS_DLQ,
    ALERTS_STREAM,
    WORKERS_GROUP,
    AlertStreamConsumer,
    ConsumeReport,
    RedisCancelRegistry,
    cancel_check_for,
)
from opspilot.ingest.triage import classify_triage

__all__ = [
    "ALERTS_DLQ",
    "ALERTS_STREAM",
    "KEY_LABEL_KEYS",
    "WORKERS_GROUP",
    "Aggregator",
    "AlertMatcher",
    "AlertStreamConsumer",
    "ConsumeReport",
    "DedupWindow",
    "FlapDetector",
    "InMemoryDedupWindow",
    "InMemoryIngestStore",
    "IncidentProfile",
    "IngestStore",
    "Ingestor",
    "NoiseReducer",
    "PostgresIngestStore",
    "RedisCancelRegistry",
    "RedisDedupWindow",
    "Suppression",
    "SuppressionReason",
    "alert_tokens",
    "cancel_check_for",
    "classify_triage",
    "default_ingestor",
    "ensure_ingest_schema",
    "fingerprint",
    "jaccard",
    "summarize_ingest_results",
    "title_for",
    "tokens_for",
]
