"""Run the spine graph asynchronously and report status transitions (design 04 §3.3)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

from langchain_core.runnables import RunnableConfig

from opspilot.graph.builder import SpineCompiledGraph
from opspilot.observability.tracing import current_tracer, record_span, span_scope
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
    trace_id = f"trace-{incident_id}"

    with span_scope(
        "invoke_agent",
        "node",
        attrs={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": "opspilot-graph",
            "ops.incident_id": incident_id,
        },
        trace_id=trace_id,
    ) as agent_handle:
        async for chunk in graph.astream(initial_state, config=config, stream_mode="updates"):
            for node_name, update in chunk.items():
                if current_tracer() is not None:
                    status_attr = (
                        update.get("status") if isinstance(update, dict) else None
                    )
                    record_span(
                        f"node.{node_name}",
                        "node",
                        attrs={
                            "gen_ai.operation.name": "invoke_agent",
                            "gen_ai.agent.name": node_name,
                            "ops.node": node_name,
                            "ops.status": status_attr if isinstance(status_attr, str) else "",
                        },
                        start=datetime.now(UTC),
                        end=datetime.now(UTC),
                        trace_id=trace_id,
                    )
                if not isinstance(update, dict):
                    continue
                status = update.get("status")
                if isinstance(status, str) and status != last_status:
                    last_status = status
                    on_status_change(incident_id, status)
        snapshot = await graph.aget_state(config)
        agent_handle.attrs["ops.final_status"] = str(snapshot.values.get("status", ""))
    return cast(IncidentState, snapshot.values)
