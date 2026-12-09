"""The incident-response workflow as a LangGraph StateGraph.

    START -> monitoring -> [incident?] -no-> END
                               |yes
                         create_incident -[duplicate]-> END
                               |
             anomaly_detection -> log_analysis -> rag_knowledge -> root_cause
                                                                    |
                 [enough evidence?] -no-> diagnostics -> root_cause (max 2 rounds) -> escalate
                               |yes
                       plan_remediation -[needs approval?]-> human_approval (interrupt) -[rejected]-> escalate
                               |no                                  |approved
                               +-------------> execute <------------+
                                                  |
                                               verify -[recovered]-> report -> store_memory -> END
                                                  |-[untried actions]-> plan_remediation
                                                  |-[re-investigate once]-> root_cause
                                                  +-[otherwise]-> escalate -> report
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy

from backend.orchestration import nodes
from backend.orchestration.graph_state import IncidentState

AGENT_TIMEOUT = 180.0  # seconds per node; agents have their own, shorter timeouts inside
DB_RETRY = RetryPolicy(max_attempts=3, initial_interval=0.5)


def build_graph() -> StateGraph:
    graph = StateGraph(IncidentState)
    graph.add_node("monitoring", nodes.monitor_node, timeout=AGENT_TIMEOUT)
    graph.add_node("create_incident", nodes.create_incident_node, retry_policy=DB_RETRY)
    graph.add_node("anomaly_detection", nodes.anomaly_node, timeout=AGENT_TIMEOUT)
    graph.add_node("log_analysis", nodes.log_node, timeout=AGENT_TIMEOUT)
    graph.add_node("rag_knowledge", nodes.rag_node, timeout=AGENT_TIMEOUT)
    graph.add_node("root_cause", nodes.root_cause_node, timeout=AGENT_TIMEOUT)
    graph.add_node("diagnostics", nodes.diagnostics_node, timeout=AGENT_TIMEOUT)
    graph.add_node("plan_remediation", nodes.plan_node, timeout=AGENT_TIMEOUT)
    graph.add_node("human_approval", nodes.approval_node)
    graph.add_node("execute", nodes.execute_node, timeout=AGENT_TIMEOUT)
    graph.add_node("verify", nodes.verify_node, timeout=AGENT_TIMEOUT * 2)
    graph.add_node("escalate", nodes.escalate_node)
    graph.add_node("report", nodes.report_node, timeout=AGENT_TIMEOUT, retry_policy=DB_RETRY)
    graph.add_node("store_memory", nodes.memory_node, retry_policy=DB_RETRY)

    graph.add_edge(START, "monitoring")
    graph.add_conditional_edges("monitoring", nodes.route_after_monitor,
                                {"create_incident": "create_incident", "end": END})
    graph.add_conditional_edges("create_incident", nodes.route_after_create,
                                {"anomaly_detection": "anomaly_detection", "end": END})
    graph.add_edge("anomaly_detection", "log_analysis")
    graph.add_edge("log_analysis", "rag_knowledge")
    graph.add_edge("rag_knowledge", "root_cause")
    graph.add_conditional_edges("root_cause", nodes.route_after_rca,
                                {"plan_remediation": "plan_remediation", "diagnostics": "diagnostics",
                                 "escalate": "escalate"})
    graph.add_edge("diagnostics", "root_cause")
    graph.add_conditional_edges("plan_remediation", nodes.route_after_plan,
                                {"human_approval": "human_approval", "execute": "execute", "escalate": "escalate"})
    graph.add_conditional_edges("human_approval", nodes.route_after_approval,
                                {"execute": "execute", "escalate": "escalate"})
    graph.add_edge("execute", "verify")
    graph.add_conditional_edges("verify", nodes.route_after_verify,
                                {"report": "report", "plan_remediation": "plan_remediation",
                                 "root_cause": "root_cause", "escalate": "escalate"})
    graph.add_edge("escalate", "report")
    graph.add_edge("report", "store_memory")
    graph.add_edge("store_memory", END)
    return graph


def compile_graph(checkpointer: Any) -> CompiledStateGraph:
    return build_graph().compile(checkpointer=checkpointer)


def mermaid() -> str:
    """Diagram generated from the compiled graph itself, so it always matches the code."""
    from langgraph.checkpoint.memory import InMemorySaver

    return compile_graph(InMemorySaver()).get_graph().draw_mermaid()
