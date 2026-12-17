"""Spine graph builder: ingest → fan-out → compact → diagnose gates → plan → HITL → finalize."""

from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer

from opspilot.agents.compact import ContextCompactor, default_compactor
from opspilot.agents.diagnose import Diagnoser, default_diagnoser
from opspilot.agents.gate import apply_edit, gate, route_gate
from opspilot.agents.investigate import (
    Investigator,
    default_investigator,
    dispatcher_node,
)
from opspilot.agents.plan import Planner, default_planner
from opspilot.graph import nodes
from opspilot.state import IncidentState

SpineGraph = StateGraph[IncidentState, None, IncidentState, IncidentState]
SpineCompiledGraph = CompiledStateGraph[IncidentState, None, IncidentState, IncidentState]

NODE_ORDER: tuple[str, ...] = (
    "ingest",
    "triage",
    "dispatcher",
    "investigate",
    "compact",
    "diagnose",
    "plan",
    "gate",
    "apply_edit",
    "execute",
    "verify",
    "finalize",
)


def build_graph(
    investigator: Investigator | None = None,
    compactor: ContextCompactor | None = None,
    diagnoser: Diagnoser | None = None,
    planner: Planner | None = None,
) -> SpineGraph:
    inv = investigator if investigator is not None else default_investigator()
    comp = compactor if compactor is not None else default_compactor()
    diag = diagnoser if diagnoser is not None else default_diagnoser()
    plan = planner if planner is not None else default_planner()
    graph: SpineGraph = StateGraph(IncidentState)
    graph.add_node("ingest", nodes.ingest)
    graph.add_node("triage", nodes.triage)
    graph.add_node("dispatcher", dispatcher_node)
    graph.add_node("investigate", inv.investigate)
    graph.add_node("compact", comp.compact)
    graph.add_node("diagnose", diag.diagnose)
    graph.add_node("plan", plan.plan)
    graph.add_node("gate", gate)
    graph.add_node("apply_edit", apply_edit)
    graph.add_node("execute", nodes.execute)
    graph.add_node("verify", nodes.verify)
    graph.add_node("finalize", nodes.finalize)

    graph.add_edge(START, "ingest")
    graph.add_edge("ingest", "triage")
    graph.add_edge("triage", "dispatcher")
    graph.add_conditional_edges("dispatcher", inv.dispatch, ["investigate"])
    graph.add_edge("investigate", "compact")
    graph.add_conditional_edges(
        "compact",
        comp.route,
        {"diagnose": "diagnose", "escalated": END},
    )
    graph.add_conditional_edges(
        "diagnose",
        diag.route,
        {
            "plan": "plan",
            "dispatcher": "dispatcher",
            "escalated": END,
        },
    )
    graph.add_conditional_edges(
        "plan",
        plan.route,
        {"gate": "gate", "escalated": END},
    )
    graph.add_conditional_edges(
        "gate",
        route_gate,
        {
            "execute": "execute",
            "apply_edit": "apply_edit",
            "finalize": "finalize",
        },
    )
    graph.add_edge("apply_edit", "gate")
    graph.add_edge("execute", "verify")
    graph.add_edge("verify", "finalize")
    graph.add_edge("finalize", END)
    return graph


def compile_graph(
    checkpointer: Checkpointer = None,
    *,
    investigator: Investigator | None = None,
    compactor: ContextCompactor | None = None,
    diagnoser: Diagnoser | None = None,
    planner: Planner | None = None,
) -> SpineCompiledGraph:
    if checkpointer is None:
        checkpointer = MemorySaver()
    return build_graph(
        investigator=investigator,
        compactor=compactor,
        diagnoser=diagnoser,
        planner=planner,
    ).compile(checkpointer=checkpointer)
