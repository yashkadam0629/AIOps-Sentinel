"""Incident simulation engine.

Synthetic mode: injects a fault into the in-process ShopStack environment, then
starts the *same* workflow a real alert would. Agents investigate the generated
telemetry independently; the expected cause is stored in `simulation_runs` (which
no agent reads) and compared with their conclusion at the end.

Live mode (Phase 6): flips a chaos switch in the Dockerised ShopStack and lets
Prometheus pick up the real effect.

The environment state (faults, versions, clock) is saved to
data/simulation_state.json, so simulations and their paused approvals survive a restart.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from backend.config import DATA_DIR
from backend.database import get_session_factory
from backend.models import SimulationRun
from backend.models.enums import RunMode, Severity
from backend.simulation.scenario_generator import SCENARIOS, get_scenario
from backend.simulation.simulated_services import ActiveFault, DeploymentRecord, SimulatedEnvironment
from backend.sources.base import Telemetry
from backend.sources.synthetic import (
    SyntheticDeploymentSource,
    SyntheticInfraBackend,
    SyntheticLogSource,
    SyntheticMetricsSource,
)
from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)
STATE_FILE = DATA_DIR / "simulation_state.json"

LiveTrigger = Callable[[str, Severity], Awaitable[dict[str, Any]]]
LiveReset = Callable[[], Awaitable[dict[str, Any]]]


class _PersistingMetrics(SyntheticMetricsSource):
    def __init__(self, env: SimulatedEnvironment, save: Callable[[], None]) -> None:
        super().__init__(env)
        self._save = save

    async def wait(self, seconds: float) -> None:
        await super().wait(seconds)
        self._save()


class _PersistingInfra(SyntheticInfraBackend):
    def __init__(self, env: SimulatedEnvironment, save: Callable[[], None]) -> None:
        super().__init__(env)
        self._save = save

    async def apply(self, action_id: str, target: str, params: dict[str, Any]) -> dict[str, Any]:
        result = await super().apply(action_id, target, params)
        self._save()
        return result


class SimulationEngine:
    def __init__(self, state_file: Path | None = STATE_FILE, seed: int = 42) -> None:
        self.state_file = state_file
        self.env = self._load() or SimulatedEnvironment(seed=seed)
        self.live_trigger: LiveTrigger | None = None
        self.live_reset: LiveReset | None = None

    # ------------------------------------------------------------------ persistence
    def save(self) -> None:
        if self.state_file is None:
            return
        env = self.env
        data = {
            "seed": env.seed, "offset_seconds": env.offset_seconds, "versions": env.versions,
            "replicas": env.replicas,
            "faults": [{"scenario": f.spec.key, "severity": f.severity.value, "onset": f.onset.isoformat(),
                        "run_id": f.run_id, "cleared_at": f.cleared_at.isoformat() if f.cleared_at else None,
                        "cleared_by": f.cleared_by} for f in env.faults],
            "deployments": [{"service": d.service, "version": d.version, "previous_version": d.previous_version,
                             "deployed_at": d.deployed_at.isoformat(), "status": d.status,
                             "deployed_by": d.deployed_by} for d in env.deployments],
        }
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.state_file)

    def _load(self) -> SimulatedEnvironment | None:
        if self.state_file is None or not self.state_file.exists():
            return None
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            env = SimulatedEnvironment(seed=int(data["seed"]), offset_seconds=float(data["offset_seconds"]))
            env.versions.update(data.get("versions", {}))
            env.replicas.update(data.get("replicas", {}))
            env.deployments = [DeploymentRecord(d["service"], d["version"], d.get("previous_version"),
                                                datetime.fromisoformat(d["deployed_at"]), d.get("status", "succeeded"),
                                                d.get("deployed_by", "ci")) for d in data.get("deployments", [])]
            for f in data.get("faults", []):
                env.faults.append(ActiveFault(
                    spec=get_scenario(f["scenario"]), severity=Severity(f["severity"]),
                    onset=datetime.fromisoformat(f["onset"]), run_id=f["run_id"],
                    cleared_at=datetime.fromisoformat(f["cleared_at"]) if f.get("cleared_at") else None,
                    cleared_by=f.get("cleared_by")))
            return env
        except Exception as exc:
            logger.warning("could not load simulation state (%s); starting clean", exc)
            return None

    # ------------------------------------------------------------------ telemetry
    def telemetry(self) -> Telemetry:
        return Telemetry(mode="synthetic", metrics=_PersistingMetrics(self.env, self.save),
                         logs=SyntheticLogSource(self.env), deployments=SyntheticDeploymentSource(self.env),
                         infra=_PersistingInfra(self.env, self.save))

    # ------------------------------------------------------------------ control
    @staticmethod
    def scenarios() -> list[dict[str, str]]:
        return [{"key": s.key, "title": s.title, "description": s.description, "service": s.primary_service}
                for s in SCENARIOS.values()]

    async def trigger(self, scenario: str, severity: Severity, mode: RunMode = RunMode.SYNTHETIC,
                      *, persist: bool = True) -> dict[str, Any]:
        spec = get_scenario(scenario)
        run_id = str(uuid.uuid4())
        fault_params: dict[str, Any] = {}
        if mode == RunMode.LIVE:
            if self.live_trigger is None:
                raise RuntimeError("live simulation is not available (ShopStack is not running)")
            fault_params = await self.live_trigger(scenario, severity)
        else:
            self.env.housekeeping()
            fault = self.env.inject(scenario, severity, run_id)
            fault_params = {"onset": fault.onset.isoformat(), "seed": self.env.seed}
            self.save()
        if persist:
            async with get_session_factory()() as session:
                session.add(SimulationRun(
                    id=uuid.UUID(run_id), scenario=scenario, severity=severity, mode=mode, seed=self.env.seed,
                    expected_cause=spec.expected_cause,
                    expected_actions=[f"{a}:{t}" + (f":{s}" if s else "") for a, t, s in spec.fixed_by],
                    fault_params=fault_params, started_at=utcnow()))
                await session.commit()
        return {"run_id": run_id, "scenario": scenario, "severity": severity.value, "mode": mode.value}

    async def reset(self, *, persist: bool = True) -> dict[str, Any]:
        removed = self.env.reset()
        self.env.offset_seconds = 0.0
        self.save()
        live: dict[str, Any] = {}
        if self.live_reset is not None:
            try:
                live = await self.live_reset()
            except Exception as exc:
                live = {"error": f"live reset failed: {type(exc).__name__}"}
        closed = 0
        if persist:
            async with get_session_factory()() as session:
                runs = (await session.scalars(select(SimulationRun).where(SimulationRun.reset_at.is_(None)))).all()
                for run in runs:
                    run.reset_at = utcnow()
                    closed += 1
                await session.commit()
        return {"faults_removed": removed, "runs_closed": closed, "live": live}

    def status(self) -> dict[str, Any]:
        now = self.env.now()
        return {
            "virtual_time": now.isoformat(), "clock_offset_seconds": round(self.env.offset_seconds, 1),
            "active_faults": [{"scenario": f.spec.key, "title": f.spec.title, "severity": f.severity.value,
                               "onset": f.onset.isoformat(), "cleared": f.cleared_at is not None,
                               "cleared_by": f.cleared_by} for f in self.env.faults],
            "versions": self.env.versions, "replicas": self.env.replicas,
        }


_engine: SimulationEngine | None = None


def get_simulation_engine() -> SimulationEngine:
    global _engine
    if _engine is None:
        _engine = SimulationEngine()
    return _engine


def set_simulation_engine(engine: SimulationEngine | None) -> None:
    global _engine
    _engine = engine
