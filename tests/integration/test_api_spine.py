"""Integration tests for the minimal API surface + SSE (docs/接口文档/01, 02; TM-IT-02)."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI

from opspilot.api import create_app
from opspilot.graph import SpineCompiledGraph

ALERT: dict[str, object] = {
    "event_id": "evt-6f2b",
    "source": "prometheus",
    "service": "svc-a",
    "metric": "container_memory_usage_bytes",
    "severity": "critical",
    "status": "firing",
    "labels": {"pod": "svc-a-7f9"},
    "starts_at": "2026-12-13T07:50:00Z",
}


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[str]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("uvicorn server did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=5)


async def _read_status_events(
    client: httpx.AsyncClient,
    *,
    expected: int = 6,
    ready: asyncio.Event | None = None,
    headers: dict[str, str] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    async with client.stream("GET", "/api/v1/events", headers=headers) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        if ready is not None:
            ready.set()
        event_id = ""
        event_name = ""
        async for line in response.aiter_lines():
            if line.startswith("id:"):
                event_id = line.split(":", 1)[1].strip()
            elif line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data: dict[str, Any] = json.loads(line.split(":", 1)[1].strip())
                if event_name == "incident.updated":
                    events.append((event_id, data))
                    if len(events) >= expected:
                        break
    return events


async def test_ingest_alert_runs_graph_to_done(
    compiled_graph: SpineCompiledGraph,
) -> None:
    app = create_app(compiled_graph)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/v1/ingest/alerts", json={"events": [ALERT]})

        assert response.status_code == 202
        body = response.json()
        assert body["summary"] == {"accepted": 1, "deduped": 0, "suppressed": 0, "invalid": 0}
        result = body["results"][0]
        assert result["event_id"] == "evt-6f2b"
        assert result["accepted"] is True
        assert result["deduped"] is False
        assert result["aggregation"] == "new"
        assert result["alert_id"] is not None
        incident_id = result["incident_id"]
        assert incident_id

        detail_response = await client.get(f"/api/v1/incidents/{incident_id}")

        assert detail_response.status_code == 200
        detail = detail_response.json()
        assert detail["incident"]["incident_id"] == incident_id
        assert detail["incident"]["thread_id"] == incident_id
        assert detail["incident"]["status"] == "done"
        assert detail["incident"]["severity"] == "critical"
        assert detail["incident"]["root_cause_id"] == "h-stub-1"
        assert detail["summary"]["rounds"] == 2
        assert detail["summary"]["evidence_count"] == 2
        assert detail["summary"]["token_spent"] == 40
        assert detail["summary"]["confidence"] == 0.9
        assert detail["state"]["status"] == "done"
        assert detail["state"]["risk_level"] == "L0"
        assert detail["state"]["progress"] == [
            "triage",
            "investigating",
            "diagnosed",
            "executing",
            "verifying",
            "done",
        ]
        assert detail["root_cause"]["status"] == "selected"
        assert detail["plan"]["action_id"] == "restart_service"
        assert detail["approval"]["action"] == "approve"


async def test_get_unknown_incident_returns_404(
    compiled_graph: SpineCompiledGraph,
) -> None:
    app = create_app(compiled_graph)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/incidents/missing")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "ERR_NOT_FOUND"


async def test_sse_streams_status_sequence_and_replays(
    compiled_graph: SpineCompiledGraph,
) -> None:
    app = create_app(compiled_graph)
    async with serve(app) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            ready = asyncio.Event()
            reader = asyncio.create_task(_read_status_events(client, ready=ready))
            await asyncio.wait_for(ready.wait(), timeout=5)

            response = await client.post("/api/v1/ingest/alerts", json={"events": [ALERT]})
            assert response.status_code == 202
            incident_id = response.json()["results"][0]["incident_id"]

            events = await asyncio.wait_for(reader, timeout=5)

            assert [data["status"] for _, data in events] == [
                "triage",
                "investigating",
                "diagnosed",
                "executing",
                "verifying",
                "done",
            ]
            assert all(data["incident_id"] == incident_id for _, data in events)
            assert all(data["changed"] == ["status"] for _, data in events)
            ids = [int(event_id) for event_id, _ in events]
            assert ids == sorted(ids)
            assert len(set(ids)) == len(events)

            replayed = await asyncio.wait_for(
                _read_status_events(client, headers={"Last-Event-ID": "0"}), timeout=5
            )
            assert [data["status"] for _, data in replayed] == [
                "triage",
                "investigating",
                "diagnosed",
                "executing",
                "verifying",
                "done",
            ]
