"""Spine graph builder: linear ingest → … → finalize (design 04 §3.10)."""

from __future__ import annotations

from itertools import pairwise

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer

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


def build_graph() -> SpineGraph:
    graph: SpineGraph = StateGraph(IncidentState)
    graph.add_node("ingest", nodes.ingest)
    graph.add_node("triage", nodes.triage)
    graph.add_node("dispatcher", nodes.dispatcher)
    graph.add_node("investigate", nodes.investigate)
    graph.add_node("compact", nodes.compact)
    graph.add_node("diagnose", nodes.diagnose)
    graph.add_node("plan", nodes.plan)
    graph.add_node("gate", nodes.gate)
    graph.add_node("execute", nodes.execute)
    graph.add_node("verify", nodes.verify)
    graph.add_node("finalize", nodes.finalize)

    graph.add_edge(START, NODE_ORDER[0])
    for source, target in pairwise(NODE_ORDER):
        graph.add_edge(source, target)
    graph.add_edge(NODE_ORDER[-1], END)
    return graph


def compile_graph(checkpointer: Checkpointer = None) -> SpineCompiledGraph:
    if checkpointer is None:
        checkpointer = MemorySaver()
    return build_graph().compile(checkpointer=checkpointer)
