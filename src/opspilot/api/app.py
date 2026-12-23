"""FastAPI application factory: services, lifespan and route registration (T11)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Literal

import structlog
from fastapi import FastAPI
from redis.asyncio import Redis

from opspilot.api.auth import AuthService
from opspilot.api.context import ApiContext, make_approval_service
from opspilot.api.errors import install_error_handlers
from opspilot.api.events import EventBroker
from opspilot.api.idempotency import IdempotencyStore
from opspilot.api.management import ManagementStore
from opspilot.api.routes import register_routes
from opspilot.api.schemas import DepsInfo
from opspilot.auditor import Auditor
from opspilot.executor.store import (
    ExecutionStore,
    InMemoryExecutionStore,
    PostgresExecutionStore,
)
from opspilot.graph import SpineCompiledGraph, compile_graph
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
)
from opspilot.ingest.store import IngestStore
from opspilot.memory import MemoryService
from opspilot.models import AlertEvent
from opspilot.observability.exporters import build_exporters
from opspilot.observability.tracing import Tracer
from opspilot.settings import get_settings
from opspilot.storage.approvals import (
    ApprovalStore,
    InMemoryApprovalStore,
    PostgresApprovalStore,
)
from opspilot.storage.audit import InMemoryAuditStore, PostgresAuditStore
from opspilot.storage.checkpoint import open_postgres_checkpointer
from opspilot.storage.memory import InMemoryMemoryStore, PostgresMemoryStore
from opspilot.storage.schema import ensure_domain_schemas
from opspilot.storage.sql import AsyncpgSqlExecutor
from opspilot.web import register_web_routes

logger = structlog.get_logger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _in_memory_ingestor() -> Ingestor:
    settings = get_settings()
    return default_ingestor(
        InMemoryIngestStore(),
        settings,
        dedup_window=InMemoryDedupWindow(),
    )


def create_app(
    graph: SpineCompiledGraph | None = None,
    *,
    ingestor: Ingestor | None = None,
    auth: AuthService | None = None,
    management: ManagementStore | None = None,
    tracer: Tracer | None = None,
) -> FastAPI:
    settings = get_settings()
    broker = EventBroker()
    injected_ingestor = ingestor is not None
    if graph is not None and ingestor is None:
        ingestor = _in_memory_ingestor()
    auth_service = auth if auth is not None else AuthService.from_settings(settings)
    tracer_service = (
        tracer
        if tracer is not None
        else Tracer(exporters=build_exporters(settings))
    )
    ingest_store: IngestStore = (
        ingestor.store if ingestor is not None else InMemoryIngestStore()
    )
    approval_store: ApprovalStore = InMemoryApprovalStore()
    execution_store: ExecutionStore = InMemoryExecutionStore()
    auditor = Auditor(InMemoryAuditStore(), clock=_utc_now)
    memory_service = MemoryService(
        InMemoryMemoryStore(), auditor=auditor, clock=_utc_now
    )
    management_store = (
        management
        if management is not None
        else ManagementStore(channels=settings.notification_channels, clock=_utc_now)
    )
    ctx = ApiContext(
        auth=auth_service,
        broker=broker,
        settings=settings,
        ingest_store=ingest_store,
        approval_store=approval_store,
        execution_store=execution_store,
        auditor=auditor,
        memory=memory_service,
        management=management_store,
        idempotency=IdempotencyStore(clock=_utc_now),
        graph=graph,
        ingestor=ingestor,
        clock=_utc_now,
        tracer=tracer_service,
    )
    ctx.approval_service = make_approval_service(
        approval_store,
        graph=graph,
        broker=broker,
        auditor=auditor,
        settings=settings,
        clock=_utc_now,
        tracer=tracer_service,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if ctx.graph is not None:
            yield
            return
        current_settings = get_settings()
        sql_executor = AsyncpgSqlExecutor(current_settings.database_url)
        await ensure_domain_schemas(sql_executor)
        if not injected_ingestor:
            ctx.ingest_store = PostgresIngestStore(sql_executor)
            ctx.approval_store = PostgresApprovalStore(sql_executor)
            ctx.execution_store = PostgresExecutionStore(sql_executor)
            audit_store = PostgresAuditStore(sql_executor)
            ctx.auditor = Auditor(audit_store, clock=_utc_now)
            ctx.memory = MemoryService(
                PostgresMemoryStore(sql_executor), auditor=ctx.auditor, clock=_utc_now
            )
            ctx.redis = Redis.from_url(current_settings.redis_url, decode_responses=True)
            ctx.ingestor = default_ingestor(
                ctx.ingest_store,
                current_settings,
                dedup_window=RedisDedupWindow(ctx.redis),
            )
        stop_consumer = asyncio.Event()
        consumer_task: asyncio.Task[None] | None = None
        async with open_postgres_checkpointer(
            current_settings.checkpoint_database_url,
            schema=current_settings.checkpoint_schema,
            min_size=current_settings.checkpoint_pool_min_size,
            max_size=current_settings.checkpoint_pool_max_size,
        ) as saver:
            ctx.graph = compile_graph(checkpointer=saver)
            ctx.approval_service = make_approval_service(
                ctx.approval_store,
                graph=ctx.graph,
                broker=broker,
                auditor=ctx.auditor,
                settings=current_settings,
                clock=_utc_now,
                tracer=ctx.tracer,
            )
            if ctx.redis is not None:
                consumer = AlertStreamConsumer(
                    ctx.redis,
                    group=current_settings.stream_group,
                    consumer=current_settings.stream_consumer_name,
                    max_delivery=current_settings.stream_max_delivery,
                    retry_base_delay_s=current_settings.stream_retry_base_delay_s,
                    reclaim_idle_ms=current_settings.stream_reclaim_idle_ms,
                    cancel_check=cancel_check_for(
                        RedisCancelRegistry(ctx.redis)
                    ),
                )

                async def handle_stream_event(event: AlertEvent) -> None:
                    await ctx.ingest_one(event)

                async def run_consumer() -> None:
                    try:
                        await consumer.run(
                            handle_stream_event,
                            stop_consumer,
                            count=current_settings.stream_read_count,
                            block_ms=current_settings.stream_block_ms,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("stream_consumer_stopped", error=str(exc))

                consumer_task = asyncio.create_task(run_consumer())

            async def check_deps() -> DepsInfo:
                postgres_state: Literal["ok", "down"] = "ok"
                redis_state: Literal["ok", "down"] = "ok"
                worker_state: Literal["ok", "down"] = "ok"
                try:
                    await sql_executor.fetch("SELECT 1 AS ok", {})
                except Exception:
                    postgres_state = "down"
                if ctx.redis is not None:
                    try:
                        await ctx.redis.ping()
                    except Exception:
                        redis_state = "down"
                if consumer_task is not None and consumer_task.done():
                    worker_state = "down"
                return DepsInfo(
                    postgres=postgres_state,
                    redis=redis_state,
                    worker=worker_state,
                )

            ctx.deps_check = check_deps
            try:
                yield
            finally:
                stop_consumer.set()
                if consumer_task is not None:
                    consumer_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await consumer_task
                ctx.graph = None
                if ctx.redis is not None:
                    await ctx.redis.aclose()
                    ctx.redis = None

    app = FastAPI(title="OpsPilot API", version="0.1.0", lifespan=lifespan)
    app.state.api_ctx = ctx
    install_error_handlers(app)
    register_routes(app, ctx)
    register_web_routes(app, ctx)
    return app



app = create_app()

__all__ = ["app", "create_app"]
