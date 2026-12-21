"""FastAPI app: alert ingest, incident detail, and SSE status stream (interface 01/02)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import count
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from opspilot.api.events import EventBroker, event_stream
from opspilot.api.schemas import (
    AlertEvent,
    IncidentDetailResponse,
    IncidentStateView,
    IncidentSummary,
    IncidentView,
    IngestRequest,
    IngestResponse,
    IngestResult,
    IngestSummary,
)
from opspilot.graph import SpineCompiledGraph, compile_graph, run_incident
from opspilot.models import Severity
from opspilot.settings import get_settings
from opspilot.state import IncidentState
from opspilot.storage.checkpoint import open_postgres_checkpointer
from opspilot.storage.schema import ensure_domain_schemas
from opspilot.storage.sql import AsyncpgSqlExecutor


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


def _title_for(alert: AlertEvent) -> str:
    if alert.summary:
        return alert.summary
    return f"{alert.service} {alert.metric or 'alert'}"


def create_app(graph: SpineCompiledGraph | None = None) -> FastAPI:
    broker = EventBroker()
    incidents: dict[str, IncidentRecord] = {}
    alert_ids = count(10241)
    graphs: dict[str, SpineCompiledGraph | None] = {"current": graph}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if graphs["current"] is not None:
            yield
            return
        settings = get_settings()
        sql_executor = AsyncpgSqlExecutor(settings.database_url)
        await ensure_domain_schemas(sql_executor)
        async with open_postgres_checkpointer(
            settings.checkpoint_database_url,
            schema=settings.checkpoint_schema,
            min_size=settings.checkpoint_pool_min_size,
            max_size=settings.checkpoint_pool_max_size,
        ) as saver:
            graphs["current"] = compile_graph(checkpointer=saver)
            try:
                yield
            finally:
                graphs["current"] = None

    app = FastAPI(title="OpsPilot API", version="0.1.0", lifespan=lifespan)

    def current_graph() -> SpineCompiledGraph:
        compiled = graphs["current"]
        if compiled is None:
            raise RuntimeError("graph is not initialized")
        return compiled

    @app.post(
        "/api/v1/ingest/alerts",
        status_code=202,
        response_model=IngestResponse,
    )
    async def ingest_alerts(body: IngestRequest) -> IngestResponse:
        results: list[IngestResult] = []
        for alert in body.events:
            incident_id = str(uuid.uuid4())
            now = datetime.now(UTC)
            record = IncidentRecord(
                incident_id=incident_id,
                thread_id=incident_id,
                title=_title_for(alert),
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
            }
            await run_incident(
                current_graph(),
                initial_state,
                _make_status_callback(record, broker),
            )
            results.append(
                IngestResult(
                    event_id=alert.event_id,
                    accepted=True,
                    deduped=False,
                    alert_id=next(alert_ids),
                    aggregation="new",
                    incident_id=incident_id,
                )
            )
        return IngestResponse(
            results=results,
            summary=IngestSummary(
                accepted=len(results), deduped=0, suppressed=0, invalid=0
            ),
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
