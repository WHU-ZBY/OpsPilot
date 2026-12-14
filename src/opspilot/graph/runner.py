"""Run the spine graph asynchronously and report status transitions (design 04 §3.3)."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from langchain_core.runnables import RunnableConfig

from opspilot.graph.builder import SpineCompiledGraph
from opspilot.state import IncidentState

StatusCallback = Callable[[str, str], None]


async def run_incident(
    graph: SpineCompiledGraph,
    initial_state: IncidentState,
    on_status_change: StatusCallback,
) -> IncidentState:
    incident_id = initial_state.get("incident_id", "")
    thread_id = initial_state.get("thread_id", incident_id)
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    last_status: str | None = initial_state.get("status")

    async for chunk in graph.astream(initial_state, config=config, stream_mode="updates"):
        for update in chunk.values():
            if not isinstance(update, dict):
                continue
            status = update.get("status")
            if isinstance(status, str) and status != last_status:
                last_status = status
                on_status_change(incident_id, status)

    snapshot = await graph.aget_state(config)
    return cast(IncidentState, snapshot.values)
