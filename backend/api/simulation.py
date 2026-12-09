"""Simulation Lab endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request

from backend.main_limiter import limiter
from backend.models.enums import RunMode
from backend.orchestration.workflow_manager import get_workflow_manager
from backend.scheduler import get_scheduler
from backend.schemas.incident_schema import SimulateRequest, SimulateResponse
from backend.security.permissions import Operator, Viewer
from backend.simulation.incident_simulator import get_simulation_engine
from backend.simulation.scenario_generator import get_scenario
from backend.sources.live import shopstack_available
from backend.utils.exceptions import ValidationFailedError

router = APIRouter(prefix="/api/simulation", tags=["simulation"])


async def start_simulation(body: SimulateRequest) -> SimulateResponse:
    try:
        get_scenario(body.scenario)
    except KeyError as exc:
        raise ValidationFailedError(str(exc)) from exc
    mode = body.mode
    if mode == "auto":
        mode = "live" if await shopstack_available() else "synthetic"
    engine = get_simulation_engine()
    run = await engine.trigger(body.scenario, body.severity, RunMode(mode))
    if mode == "live":
        # Real faults need a few scrapes before they show; the scheduler's monitoring loop detects
        # the incident and links it to this run.
        get_scheduler().pending_live_run = run["run_id"]
        return SimulateResponse(**run, incident_id=None, incident_code=None, thread_id=None,
                                message="Fault injected into ShopStack. Detection follows within about a minute.")
    result = await get_workflow_manager().start("synthetic", simulation_run_id=run["run_id"])
    message = ("Incident detected; the agents are investigating." if result.get("incident_id") else
               "Merged into an open incident." if result.get("duplicate_of") else "No incident was detected.")
    return SimulateResponse(**run, incident_id=result.get("incident_id") or result.get("duplicate_of"),
                            incident_code=result.get("incident_code"), thread_id=result.get("thread_id"),
                            message=message)


@router.get("/scenarios")
async def scenarios(_: Viewer) -> list[dict[str, str]]:
    return get_simulation_engine().scenarios()


@router.post("/simulate", response_model=SimulateResponse, status_code=202)
@limiter.limit("10/minute")
async def simulate(request: Request, body: SimulateRequest, _: Operator) -> SimulateResponse:
    return await start_simulation(body)


@router.post("/reset")
async def reset(_: Operator) -> dict[str, Any]:
    return await get_simulation_engine().reset()


@router.get("/status")
async def status(_: Viewer) -> dict[str, Any]:
    engine = get_simulation_engine()
    try:
        live = await asyncio.wait_for(shopstack_available(), timeout=6)
    except asyncio.TimeoutError:
        live = False
    return {**engine.status(), "live_available": live, "monitoring_mode": get_scheduler().mode}
