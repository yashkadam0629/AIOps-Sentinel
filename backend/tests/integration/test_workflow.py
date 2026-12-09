"""End-to-end incident lifecycle through the real LangGraph workflow, PostgreSQL
checkpoints and persistence (synthetic telemetry, mock LLM, in-memory vector store)."""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from backend import approval_manager
from backend.database import get_session_factory
from backend.models import (
    ApprovalRequest,
    AuditLog,
    Incident,
    IncidentEvent,
    IncidentReport,
    RemediationAction,
    SimulationRun,
)
from backend.models.enums import ApprovalStatus, IncidentStatus, RunMode, Severity
from backend.orchestration.checkpointer import open_checkpointer
from backend.orchestration.workflow_manager import WorkflowManager, set_workflow_manager
from backend.simulation import scenario_generator
from backend.simulation.incident_simulator import SimulationEngine

pytestmark = pytest.mark.db


async def run_scenario(stack: dict[str, Any], scenario: str, *, approve: bool = True,
                       severity: Severity = Severity.P1) -> dict[str, Any]:
    engine: SimulationEngine = stack["engine"]
    manager: WorkflowManager = stack["manager"]
    run = await engine.trigger(scenario, severity, RunMode.SYNTHETIC)
    result = await manager.start("synthetic", simulation_run_id=run["run_id"])
    assert result["incident_id"], f"{scenario} was not detected: {result}"
    thread = result["thread_id"]
    for _ in range(600):
        await asyncio.sleep(0.05)
        if await manager.is_waiting(thread):
            pending = await approval_manager.pending_for_incident(result["incident_id"])
            assert pending is not None
            await approval_manager.decide(pending.id, stack["user"], "approved" if approve else "rejected",
                                          "test decision")
            continue
        if thread not in manager.running():
            break
    await manager.wait(thread)
    return {**result, "run_id": run["run_id"]}


async def _incident(incident_id: str) -> Incident:
    async with get_session_factory()() as session:
        inc = await session.get(Incident, uuid.UUID(incident_id))
        assert inc is not None
        return inc


@pytest.mark.parametrize("scenario", sorted(scenario_generator.SCENARIOS))
async def test_full_lifecycle_resolves_every_scenario(stack: dict[str, Any], scenario: str) -> None:
    result = await run_scenario(stack, scenario)
    incident = await _incident(result["incident_id"])
    assert incident.status == IncidentStatus.RESOLVED, f"{scenario} ended {incident.status}"
    assert incident.resolved_at is not None and incident.code.startswith("INC-")
    async with get_session_factory()() as session:
        run = await session.get(SimulationRun, uuid.UUID(result["run_id"]))
        assert run is not None and run.matched is True, f"diagnosed {run.diagnosed_cause if run else None}"
        report = await session.scalar(select(IncidentReport).where(IncidentReport.incident_id == incident.id))
        assert report is not None and report.pdf_path
        events = await session.scalar(select(func.count()).select_from(IncidentEvent).where(
            IncidentEvent.incident_id == incident.id))
        assert events and events >= 10
        audits = await session.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.incident_id == incident.id))
        assert audits and audits >= 2  # action started + finished
    assert await stack["store"].count("incident_memory") >= 1


async def test_rejected_action_escalates_with_report(stack: dict[str, Any]) -> None:
    result = await run_scenario(stack, "db_pool_exhaustion", approve=False)
    incident = await _incident(result["incident_id"])
    assert incident.status == IncidentStatus.ESCALATED
    async with get_session_factory()() as session:
        actions = (await session.scalars(select(RemediationAction).where(
            RemediationAction.incident_id == incident.id))).all()
        assert all(a.executed_at is None for a in actions), "a rejected action must never run"
        assert await session.scalar(select(IncidentReport.id).where(IncidentReport.incident_id == incident.id))
    await stack["engine"].reset(persist=False)


async def test_failed_remediation_tries_next_action(stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    spec = scenario_generator.SCENARIOS["db_pool_exhaustion"]
    only_restart = dataclasses.replace(spec, fixed_by=(("restart_container", "payment-api", None),))
    monkeypatch.setitem(scenario_generator.SCENARIOS, "db_pool_exhaustion", only_restart)
    result = await run_scenario(stack, "db_pool_exhaustion")
    incident = await _incident(result["incident_id"])
    assert incident.status == IncidentStatus.RESOLVED
    async with get_session_factory()() as session:
        actions = (await session.scalars(select(RemediationAction).where(
            RemediationAction.incident_id == incident.id).order_by(RemediationAction.created_at))).all()
        assert [(a.action_id, a.verified) for a in actions] == [("reset_db_pool", False),
                                                                 ("restart_container", True)]


async def test_viewer_cannot_approve(stack: dict[str, Any]) -> None:
    from backend.utils.exceptions import PermissionDeniedError

    engine: SimulationEngine = stack["engine"]
    run = await engine.trigger("high_cpu", Severity.P1, RunMode.SYNTHETIC)
    result = await stack["manager"].start("synthetic", simulation_run_id=run["run_id"])
    for _ in range(200):
        await asyncio.sleep(0.05)
        if await stack["manager"].is_waiting(result["thread_id"]):
            break
    pending = await approval_manager.pending_for_incident(result["incident_id"])
    assert pending is not None
    with pytest.raises(PermissionDeniedError):
        await approval_manager.decide(pending.id, stack["viewer"], "approved")
    await approval_manager.decide(pending.id, stack["user"], "rejected")
    await stack["manager"].wait(result["thread_id"])
    await engine.reset(persist=False)


async def test_paused_approval_survives_restart(stack: dict[str, Any]) -> None:
    engine: SimulationEngine = stack["engine"]
    run = await engine.trigger("failed_deployment", Severity.P1, RunMode.SYNTHETIC)
    first: WorkflowManager = stack["manager"]
    result = await first.start("synthetic", simulation_run_id=run["run_id"])
    thread = result["thread_id"]
    for _ in range(200):
        await asyncio.sleep(0.05)
        if await first.is_waiting(thread):
            break
    assert (await _incident(result["incident_id"])).status == IncidentStatus.AWAITING_APPROVAL

    # Simulated restart: new simulation engine loaded from its state file, new checkpointer connection.
    restarted_engine = SimulationEngine(state_file=stack["tmp"] / "sim.json")
    assert any(f.spec.key == "failed_deployment" for f in restarted_engine.env.faults)
    from backend.orchestration.runtime import get_runtime

    get_runtime().telemetry_factories["synthetic"] = restarted_engine.telemetry
    async with open_checkpointer(test=True) as saver:
        second = WorkflowManager(saver)
        set_workflow_manager(second)
        recovered = await second.recover()
        assert recovered["waiting_for_approval"] >= 1
        pending = await approval_manager.pending_for_incident(result["incident_id"])
        assert pending is not None and pending.status == ApprovalStatus.PENDING
        await approval_manager.decide(pending.id, stack["user"], "approved")
        await second.wait(thread)
        set_workflow_manager(first)
    incident = await _incident(result["incident_id"])
    assert incident.status == IncidentStatus.RESOLVED
    async with get_session_factory()() as session:
        req = await session.get(ApprovalRequest, pending.id)
        assert req is not None and req.status == ApprovalStatus.APPROVED


async def test_quiet_system_creates_no_incident(stack: dict[str, Any]) -> None:
    await stack["engine"].reset(persist=False)
    result = await stack["manager"].start("synthetic")
    assert result["incident_id"] is None and result["status"] == "no_incident"


async def test_scheduler_history_prediction_and_detection(stack: dict[str, Any]) -> None:
    import importlib.util

    from backend.models import MetricSample
    from backend.scheduler import Scheduler

    spec = importlib.util.spec_from_file_location(
        "seed_db", Path(__file__).resolve().parents[3] / "scripts" / "seed_database.py")
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    async with get_session_factory()() as session:
        await seed.seed_services(session)
        await session.commit()

    scheduler = Scheduler()
    scheduler.mode = "synthetic"
    assert await scheduler.record_history() >= 30
    async with get_session_factory()() as session:
        assert (await session.scalar(select(func.count()).select_from(MetricSample))) >= 30

    engine: SimulationEngine = stack["engine"]
    await engine.reset(persist=False)
    await engine.trigger("memory_exhaustion", Severity.P2, RunMode.SYNTHETIC)
    assert await scheduler.predict_once() >= 1  # memory trend on orders-api

    result = await scheduler.monitor_once()  # detects the injected fault and opens an incident
    assert result is not None and result["incident_id"]
    manager: WorkflowManager = stack["manager"]
    for _ in range(300):
        await asyncio.sleep(0.05)
        if await manager.is_waiting(result["thread_id"]):
            pending = await approval_manager.pending_for_incident(result["incident_id"])
            assert pending is not None
            await approval_manager.decide(pending.id, stack["user"], "approved")
        elif result["thread_id"] not in manager.running():
            break
    await manager.wait(result["thread_id"])
    assert (await _incident(result["incident_id"])).status == IncidentStatus.RESOLVED


async def test_incident_replay_reinvestigates_in_isolation(stack: dict[str, Any]) -> None:
    from backend.services.replay_service import replay_incident

    original = await run_scenario(stack, "slow_api")
    async with get_session_factory()() as session:
        incident = await session.get(Incident, uuid.UUID(original["incident_id"]))
        assert incident is not None and incident.status == IncidentStatus.RESOLVED
        replay = await replay_incident(session, incident)
    assert replay["incident_id"] and replay["incident_id"] != original["incident_id"]
    manager: WorkflowManager = stack["manager"]
    for _ in range(300):
        await asyncio.sleep(0.05)
        if await manager.is_waiting(replay["thread_id"]):
            pending = await approval_manager.pending_for_incident(replay["incident_id"])
            assert pending is not None
            await approval_manager.decide(pending.id, stack["user"], "approved")
        elif replay["thread_id"] not in manager.running():
            break
    await manager.wait(replay["thread_id"])
    replayed = await _incident(replay["incident_id"])
    assert replayed.mode == RunMode.REPLAY and replayed.status == IncidentStatus.RESOLVED
    assert replayed.root_cause_summary == incident.root_cause_summary
    # The live simulation environment was not touched by the replay's remediation.
    assert not any(f.cleared_by and f.run_id.startswith("replay-") for f in stack["engine"].env.faults)


async def test_correlated_alert_merges_into_open_incident(stack: dict[str, Any]) -> None:
    engine: SimulationEngine = stack["engine"]
    manager: WorkflowManager = stack["manager"]
    run = await engine.trigger("high_cpu", Severity.P1, RunMode.SYNTHETIC)
    first = await manager.start("synthetic", simulation_run_id=run["run_id"])
    for _ in range(200):
        await asyncio.sleep(0.05)
        if await manager.is_waiting(first["thread_id"]):
            break
    second = await manager.start("synthetic")  # same fault still active -> same correlation key
    assert second["duplicate_of"] == first["incident_id"] and second["incident_id"] is None
    pending = await approval_manager.pending_for_incident(first["incident_id"])
    assert pending is not None
    await approval_manager.decide(pending.id, stack["user"], "approved")
    await manager.wait(first["thread_id"])
