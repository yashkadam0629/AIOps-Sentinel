"""Proves the property the approval workflow depends on: a LangGraph thread paused
at an `interrupt()` can be resumed by a *new* checkpointer connection, i.e.
after the application restarts."""

from __future__ import annotations

import uuid
from typing import TypedDict

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.orchestration.checkpointer import open_checkpointer

pytestmark = pytest.mark.db


class State(TypedDict):
    steps: list[str]
    decision: str


def propose(state: State) -> dict:
    return {"steps": state["steps"] + ["proposed restart"]}


def approval(state: State) -> dict:
    decision = interrupt({"action": "restart_container", "service": "payment-api"})
    return {"decision": decision, "steps": state["steps"] + [f"decision={decision}"]}


def execute(state: State) -> dict:
    return {"steps": state["steps"] + ["executed" if state["decision"] == "approved" else "skipped"]}


def build() -> StateGraph:
    graph = StateGraph(State)
    graph.add_node("propose", propose)
    graph.add_node("approval", approval)
    graph.add_node("execute", execute)
    graph.add_edge(START, "propose")
    graph.add_edge("propose", "approval")
    graph.add_edge("approval", "execute")
    graph.add_edge("execute", END)
    return graph


async def test_interrupted_thread_resumes_after_restart(db_ready: None) -> None:
    config = {"configurable": {"thread_id": f"test-{uuid.uuid4()}"}}

    # "Process 1": run until the approval interrupt, then the connection closes.
    async with open_checkpointer(test=True) as saver:
        app = build().compile(checkpointer=saver)
        await app.ainvoke({"steps": [], "decision": ""}, config)
        snapshot = await app.aget_state(config)
        assert snapshot.next == ("approval",)
        assert snapshot.tasks[0].interrupts[0].value["action"] == "restart_container"

    # "Process 2": a brand-new connection resumes the same thread.
    async with open_checkpointer(test=True) as saver:
        app = build().compile(checkpointer=saver)
        result = await app.ainvoke(Command(resume="approved"), config)
        assert result["steps"] == ["proposed restart", "decision=approved", "executed"]
        assert (await app.aget_state(config)).next == ()
