"""Spine graph builder: ingest → fan-out → compact → diagnose gates → … → finalize."""

from __future__ import annotations

from itertools import pairwise

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer

from opspilot.agents.compact import ContextCompactor, default_compactor
from opspilot.agents.diagnose import Diagnoser, default_diagnoser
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
    graph.add_node("gate", nodes.gate)
    graph.add_node("execute", nodes.execute)
    graph.add_node("verify", nodes.verify)
    graph.add_node("finalize", nodes.finalize)

    graph.add_edge(START, NODE_ORDER[0])
    for source, target in pairwise(NODE_ORDER):
        if (source, target) == ("dispatcher", "investigate"):
            graph.add_conditional_edges("dispatcher", inv.dispatch, ["investigate"])
        elif (source, target) == ("compact", "diagnose"):
            graph.add_conditional_edges(
                "compact",
                comp.route,
                {"diagnose": "diagnose", "escalated": END},
            )
        elif (source, target) == ("diagnose", "plan"):
            graph.add_conditional_edges(
                "diagnose",
                diag.route,
                {
                    "plan": "plan",
                    "dispatcher": "dispatcher",
                    "escalated": END,
                },
            )
        elif (source, target) == ("plan", "gate"):
            graph.add_conditional_edges(
                "plan",
                plan.route,
                {"gate": "gate", "escalated": END},
            )
        else:
            graph.add_edge(source, target)
    graph.add_edge(NODE_ORDER[-1], END)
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
