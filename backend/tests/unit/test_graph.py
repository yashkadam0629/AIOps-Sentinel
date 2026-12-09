"""LangGraph routing without a database (in-memory checkpointer, persist=False)."""

from __future__ import annotations

import asyncio

from langgraph.checkpoint.memory import InMemorySaver

from backend.llm.providers.mock import MockLLMProvider
from backend.models.enums import RunMode, Severity
from backend.orchestration.incident_graph import mermaid
from backend.orchestration.runtime import Runtime, set_runtime
from backend.orchestration.workflow_manager import WorkflowManager
from backend.rag.vector_store import VectorStore
from backend.simulation.incident_simulator import SimulationEngine


async def _run(scenario: str | None, decision: str = "approved") -> dict:
    engine = SimulationEngine(state_file=None, seed=8)
    set_runtime(Runtime(telemetry_factories={"synthetic": engine.telemetry}, persist=False,
                        vector_store=VectorStore.in_memory(), llm=MockLLMProvider()))
    manager = WorkflowManager(InMemorySaver())
    try:
        if scenario:
            await engine.trigger(scenario, Severity.P1, RunMode.SYNTHETIC, persist=False)
        result = await manager.start("synthetic")
        thread = result["thread_id"]
        interrupts = 0
        for _ in range(400):
            await asyncio.sleep(0.02)
            if await manager.is_waiting(thread):
                interrupts += 1
                info = await manager.state(thread)
                assert info["interrupts"][0]["proposal"]["action_id"]
                await manager.resume(thread, {"decision": decision, "user": "tester"})
            elif thread not in manager.running():
                break
        await manager.wait(thread)
        values = (await manager.state(thread))["values"]
        values["_interrupts"] = interrupts
        return values
    finally:
        manager.close()


async def test_no_incident_ends_after_monitoring() -> None:
    values = await _run(None)
    assert values["status"] == "no_incident" and "rca" not in values


async def test_approved_flow_resolves() -> None:
    values = await _run("db_pool_exhaustion")
    assert values["status"] == "resolved" and values["_interrupts"] == 1
    assert values["executions"][0]["action_id"] == "reset_db_pool"
    assert values["verification"]["recovered"] is True
    kinds = {e["kind"] for e in values["evidence"]}
    assert {"metric", "log", "anomaly", "deployment"} <= kinds


async def test_rejected_flow_escalates_without_executing() -> None:
    values = await _run("high_cpu", decision="rejected")
    assert values["status"] == "escalated"
    assert values.get("executions", []) == []
    assert "rejected" in values["escalation_reason"]


def test_mermaid_diagram_comes_from_the_compiled_graph() -> None:
    diagram = mermaid()
    for node in ("monitoring", "root_cause", "human_approval", "verify", "store_memory"):
        assert node in diagram
