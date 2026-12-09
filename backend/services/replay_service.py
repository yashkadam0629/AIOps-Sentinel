"""Incident replay (advanced feature G).

A simulated incident can be replayed exactly: its fault (scenario, severity,
seed and onset time) is rebuilt in a fresh, isolated synthetic environment whose
clock is set back to the original detection time. A new workflow thread then
investigates it, so engineers can watch the agents work again or compare agent
versions. Remediation in a replay acts only on that isolated environment.

Live incidents cannot be replayed this way: their raw telemetry at the time is
not reproducible.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Incident, SimulationRun
from backend.models.enums import RunMode
from backend.orchestration.runtime import get_runtime
from backend.orchestration.workflow_manager import get_workflow_manager
from backend.simulation.simulated_services import SimulatedEnvironment
from backend.sources.synthetic import synthetic_telemetry
from backend.utils.exceptions import ConflictError
from backend.utils.helpers import utcnow


async def replay_incident(session: AsyncSession, incident: Incident) -> dict[str, Any]:
    run = await session.scalar(select(SimulationRun).where(SimulationRun.incident_id == incident.id))
    if run is None or run.mode != RunMode.SYNTHETIC or "onset" not in run.fault_params:
        raise ConflictError("Replay is available for incidents produced by the synthetic simulator")

    env = SimulatedEnvironment(seed=int(run.seed or 42))
    env.offset_seconds = (incident.detected_at - utcnow()).total_seconds()  # clock back to detection time
    fault = env.inject(run.scenario, run.severity, run_id=f"replay-{run.id}")
    fault.onset = datetime.fromisoformat(run.fault_params["onset"])
    telemetry = synthetic_telemetry(env)
    telemetry.mode = "replay"

    thread_id = str(uuid.uuid4())
    get_runtime().thread_telemetry[thread_id] = telemetry
    result = await get_workflow_manager().start("replay", thread_id=thread_id)
    return {"replay_of": incident.code, **result,
            "note": "Replay runs in an isolated copy of the simulated environment."}
