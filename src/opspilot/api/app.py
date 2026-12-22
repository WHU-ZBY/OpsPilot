"""FastAPI app: alert ingest, incident detail, and SSE status stream (interface 01/02)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sse_starlette.sse import EventSourceResponse

from opspilot.api.events import EventBroker, event_stream
from opspilot.api.schemas import (
    IncidentDetailResponse,
    IncidentStateView,
    IncidentSummary,
    IncidentView,
    IngestRequest,
    IngestResponse,
    IngestResult,
)
from opspilot.graph import SpineCompiledGraph, compile_graph, run_incident
from opspilot.ingest import (
    AlertStreamConsumer,
    Ingestor,
    InMemoryDedupWindow,
    InMemoryIngestStore,
    PostgresIngestStore,
    RedisCancelRegistry,
    RedisDedupWindow,
    cancel_check_for,
    default_ingestor,
    summarize_ingest_results,
    title_for,
)
from opspilot.models import AlertEvent, Severity
from opspilot.settings import get_settings
from opspilot.state import IncidentState
from opspilot.storage.checkpoint import open_postgres_checkpointer
from opspilot.storage.schema import ensure_domain_schemas
from opspilot.storage.sql import AsyncpgSqlExecutor

logger = structlog.get_logger(__name__)


@dataclass
class IncidentRecord:
    incident_id: str
    thread_id: str
    title: str
    severity: Severity
    created_at: datetime
    updated_at: datetime
    progress: list[str] = field(default_factory=list)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _make_status_callback(
    record: IncidentRecord, broker: EventBroker
) -> Callable[[str, str], None]:
    def callback(incident_id: str, status: str) -> None:
        record.progress.append(status)
        record.updated_at = datetime.now(UTC)
        broker.publish(
            "incident.updated",
            {
                "incident_id": incident_id,
                "status": status,
                "changed": ["status"],
                "trace_id": f"trace-{incident_id}",
            },
        )

    return callback


def _in_memory_ingestor() -> Ingestor:
    settings = get_settings()
    return default_ingestor(
        InMemoryIngestStore(),
        settings,
        dedup_window=InMemoryDedupWindow(),
    )


@dataclass
class _Runtime:
    graph: SpineCompiledGraph | None = None
    ingestor: Ingestor | None = None
    redis: Redis | None = None


def create_app(
    graph: SpineCompiledGraph | None = None,
    *,
    ingestor: Ingestor | None = None,
) -> FastAPI:
    broker = EventBroker()
    incidents: dict[str, IncidentRecord] = {}
    runtime = _Runtime(graph=graph, ingestor=ingestor)
    if runtime.graph is not None and runtime.ingestor is None:
        runtime.ingestor = _in_memory_ingestor()

    def current_graph() -> SpineCompiledGraph:
        compiled = runtime.graph
        if compiled is None:
            raise RuntimeError("graph is not initialized")
        return compiled

    def current_ingestor() -> Ingestor:
        active = runtime.ingestor
        if active is None:
            raise RuntimeError("ingestor is not initialized")
        return active

    async def investigate_new_incident(alert: AlertEvent, incident_id: str) -> None:
        now = datetime.now(UTC)
        record = incidents.get(incident_id)
        if record is not None:
            return
        record = IncidentRecord(
            incident_id=incident_id,
            thread_id=incident_id,
            title=title_for(alert),
            severity=alert.severity,
            created_at=now,
            updated_at=now,
        )
        incidents[incident_id] = record
        initial_state: IncidentState = {
            "incident_id": incident_id,
            "thread_id": incident_id,
            "alert_ids": [alert.event_id],
            "state_version": 0,
            "alert": alert,
        }
        final_state = await run_incident(
            current_graph(),
            initial_state,
            _make_status_callback(record, broker),
        )
        final_status = final_state.get("status")
        if final_status is not None:
            await current_ingestor().sync_incident_status(incident_id, final_status)

    async def ingest_one(alert: AlertEvent) -> IngestResult:
        result = await current_ingestor().ingest_event(alert)
        if result.aggregation == "new" and result.incident_id is not None:
            await investigate_new_incident(alert, result.incident_id)
        return result

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if runtime.graph is not None:
            yield
            return
        settings = get_settings()
        sql_executor = AsyncpgSqlExecutor(settings.database_url)
        await ensure_domain_schemas(sql_executor)
        if runtime.ingestor is None:
            runtime.redis = Redis.from_url(settings.redis_url, decode_responses=True)
            runtime.ingestor = default_ingestor(
                PostgresIngestStore(sql_executor),
                settings,
                dedup_window=RedisDedupWindow(runtime.redis),
            )
        stop_consumer = asyncio.Event()
        consumer_task: asyncio.Task[None] | None = None
        async with open_postgres_checkpointer(
            settings.checkpoint_database_url,
            schema=settings.checkpoint_schema,
            min_size=settings.checkpoint_pool_min_size,
            max_size=settings.checkpoint_pool_max_size,
        ) as saver:
            runtime.graph = compile_graph(checkpointer=saver)
            if runtime.redis is not None:
                consumer = AlertStreamConsumer(
                    runtime.redis,
                    group=settings.stream_group,
                    consumer=settings.stream_consumer_name,
                    max_delivery=settings.stream_max_delivery,
                    retry_base_delay_s=settings.stream_retry_base_delay_s,
                    reclaim_idle_ms=settings.stream_reclaim_idle_ms,
                    cancel_check=cancel_check_for(
                        RedisCancelRegistry(runtime.redis)
                    ),
                )

                async def handle_stream_event(event: AlertEvent) -> None:
                    await ingest_one(event)

                async def run_consumer() -> None:
                    try:
                        await consumer.run(
                            handle_stream_event,
                            stop_consumer,
                            count=settings.stream_read_count,
                            block_ms=settings.stream_block_ms,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("stream_consumer_stopped", error=str(exc))

                consumer_task = asyncio.create_task(run_consumer())
            try:
                yield
            finally:
                stop_consumer.set()
                if consumer_task is not None:
                    consumer_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await consumer_task
                runtime.graph = None
                if runtime.redis is not None:
                    await runtime.redis.aclose()
                    runtime.redis = None

    app = FastAPI(title="OpsPilot API", version="0.1.0", lifespan=lifespan)

    @app.post(
        "/api/v1/ingest/alerts",
        status_code=202,
        response_model=IngestResponse,
    )
    async def ingest_alerts(body: IngestRequest) -> IngestResponse:
        active_ingestor = current_ingestor()
        results = [await active_ingestor.ingest_event(alert) for alert in body.events]
        for alert, result in zip(body.events, results, strict=True):
            if result.aggregation == "new" and result.incident_id is not None:
                await investigate_new_incident(alert, result.incident_id)
        return IngestResponse(
            results=results,
            summary=summarize_ingest_results(results),
        )

    @app.get(
        "/api/v1/incidents/{incident_id}",
        response_model=IncidentDetailResponse,
    )
    async def get_incident(
        incident_id: str,
    ) -> IncidentDetailResponse | JSONResponse:
        record = incidents.get(incident_id)
        if record is None:
            return _error(404, "ERR_NOT_FOUND", f"incident {incident_id} not found")

        snapshot = current_graph().get_state(
            {"configurable": {"thread_id": record.thread_id}}
        )
        values: dict[str, Any] = snapshot.values
        if not values:
            return _error(404, "ERR_NOT_FOUND", f"incident {incident_id} not found")

        root_cause = values.get("root_cause")
        risk_level = values.get("risk_level")
        status = values.get("status", "triage")
        incident = IncidentView(
            incident_id=record.incident_id,
            title=record.title,
            status=status,
            risk_level=risk_level,
            severity=record.severity,
            root_cause_id=root_cause.id if root_cause is not None else None,
            thread_id=record.thread_id,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )
        summary = IncidentSummary(
            rounds=values.get("investigation_rounds", 0),
            evidence_count=len(values.get("evidence", [])),
            token_spent=values.get("token_spent", 0),
            confidence=values.get("confidence", 0.0),
        )
        state = IncidentStateView(
            status=status,
            risk_level=risk_level,
            progress=list(record.progress),
        )
        return IncidentDetailResponse(
            incident=incident,
            summary=summary,
            state=state,
            root_cause=root_cause,
            plan=values.get("plan"),
            approval=values.get("approval"),
        )

    @app.get("/api/v1/events")
    async def stream_events(
        request: Request,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        since: str | None = None,
        scope: str | None = None,
    ) -> EventSourceResponse:
        after = last_event_id if last_event_id is not None else since
        scopes = (
            {item.strip() for item in scope.split(",") if item.strip()}
            if scope is not None
            else None
        )
        return EventSourceResponse(event_stream(broker, request, after, scopes))

    return app


app = create_app()
