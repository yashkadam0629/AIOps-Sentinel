"""Background loops: continuous monitoring, metric history and predictive analysis.

* Monitoring (every MONITOR_INTERVAL_SECONDS): runs the Monitoring agent against
  the active telemetry mode. Only when it detects an incident is a workflow thread
  started (with the alert pre-filled), so idle passes do not create checkpoints.
* History (every METRIC_HISTORY_INTERVAL_SECONDS): stores a snapshot of every
  metric in `metric_samples` for trends, forecasting and dashboards.
* Predictive (every PREDICTIVE_INTERVAL_SECONDS): runs the Predictive agent and
  stores its risk assessments.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select

from backend.agents.monitoring_agent import MonitoringAgent, MonitoringInput
from backend.agents.predictive_analysis_agent import PredictiveAnalysisAgent, PredictiveInput
from backend.config import get_settings
from backend.database import get_session_factory
from backend.models import MetricSample, RiskAssessment, Service
from backend.models.enums import RunMode
from backend.orchestration.runtime import get_runtime
from backend.orchestration.workflow_manager import get_workflow_manager
from backend.simulation.simulated_services import METRICS
from backend.simulation.topology import MONITORED_SERVICES
from backend.sources.live import shopstack_available
from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)


class Scheduler:
    def __init__(self) -> None:
        self._tasks: list[asyncio.Task[None]] = []
        self.mode: str = "synthetic"
        self.last_run: dict[str, str] = {}
        self.pending_live_run: str | None = None  # live simulation waiting to be detected

    async def active_mode(self) -> str:
        setting = get_settings().simulation_mode
        if setting == "synthetic":
            return "synthetic"
        live = await shopstack_available()
        if setting == "live" and not live:
            logger.warning("SIMULATION_MODE=live but ShopStack is not being scraped; using synthetic telemetry")
        return "live" if live else "synthetic"

    def start(self) -> None:
        settings = get_settings()
        self._tasks = [
            asyncio.create_task(self._loop("mode", 60, self._refresh_mode)),
            asyncio.create_task(self._loop("monitoring", settings.monitor_interval_seconds, self.monitor_once)),
            asyncio.create_task(self._loop("history", settings.metric_history_interval_seconds, self.record_history)),
            asyncio.create_task(self._loop("predictive", settings.predictive_interval_seconds, self.predict_once)),
        ]
        logger.info("Scheduler started")

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _loop(self, name: str, interval: float, fn: Callable[[], Awaitable[Any]]) -> None:
        await asyncio.sleep(3)
        while True:
            try:
                await fn()
                self.last_run[name] = utcnow().isoformat()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("scheduler task %s failed: %s", name, exc)
            await asyncio.sleep(interval)

    async def _refresh_mode(self) -> None:
        mode = await self.active_mode()
        if mode != self.mode:
            logger.info("Monitoring mode: %s", mode)
        self.mode = mode

    async def monitor_once(self) -> dict[str, Any] | None:
        manager = get_workflow_manager()
        if self.mode == "synthetic" and manager.running():
            return None  # simulated incidents already start their own workflow
        runtime = get_runtime()
        ctx = runtime.context(self.mode, None)
        out = await MonitoringAgent().execute(ctx, MonitoringInput())
        if not out.alert.incident_detected:
            return None
        alert = out.alert.model_dump(mode="json")
        run_id, self.pending_live_run = (self.pending_live_run, None) if self.mode == "live" else (None, self.pending_live_run)
        result = await manager.start(self.mode, alert=alert, simulation_run_id=run_id, wait_seconds=30)
        if result.get("incident_id"):
            logger.info("Scheduler opened %s (%s)", result.get("incident_code"), out.alert.description)
        return result

    async def record_history(self) -> int:
        runtime = get_runtime()
        telemetry = runtime.telemetry(self.mode)
        snapshot = await telemetry.metrics.snapshot(list(MONITORED_SERVICES))
        ts = telemetry.metrics.now()
        async with get_session_factory()() as session:
            services = {s.name: s.id for s in (await session.scalars(select(Service))).all()}
            count = 0
            for service, values in snapshot.items():
                if service not in services:
                    continue
                for metric in METRICS:
                    if metric in values:
                        session.add(MetricSample(service_id=services[service], metric=metric,
                                                 value=float(values[metric]), ts=ts, source=RunMode(self.mode)))
                        count += 1
            await session.commit()
        return count

    async def predict_once(self) -> int:
        runtime = get_runtime()
        ctx = runtime.context(self.mode, None)
        out = await PredictiveAnalysisAgent().execute(ctx, PredictiveInput(history_minutes=120))
        async with get_session_factory()() as session:
            services = {s.name: s.id for s in (await session.scalars(select(Service))).all()}
            for f in out.forecasts:
                if f.service in services:
                    session.add(RiskAssessment(
                        service_id=services[f.service], metric=f.metric, risk_level=f.risk_level,
                        eta_low=f.eta_low, eta_high=f.eta_high, method=f.method, recommendation=f.recommendation,
                        details={"current_value": f.current_value, "threshold": f.threshold,
                                 "slope_per_hour": f.slope_per_hour, "note": f.note}))
            await session.commit()
        return len(out.forecasts)


_scheduler = Scheduler()


def get_scheduler() -> Scheduler:
    return _scheduler
