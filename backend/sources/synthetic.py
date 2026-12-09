"""Source adapters backed by the in-process SimulatedEnvironment."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from backend.schemas.agent_schema import LogRecord, MetricPoint
from backend.simulation.simulated_services import SimulatedEnvironment
from backend.sources.base import DeploymentSource, InfraBackend, LogSource, MetricsSource, Telemetry


class SyntheticMetricsSource(MetricsSource):
    mode = "synthetic"

    def __init__(self, env: SimulatedEnvironment) -> None:
        self.env = env

    def now(self) -> datetime:
        return self.env.now()

    async def snapshot(self, services: list[str]) -> dict[str, dict[str, float]]:
        return self.env.snapshot(services)

    async def series(self, service: str, metric: str, start: datetime, end: datetime) -> list[MetricPoint]:
        return [MetricPoint(ts=ts, value=v) for ts, v in self.env.series(service, metric, start, end)]

    async def wait(self, seconds: float) -> None:
        self.env.advance(seconds)

    def describe_query(self, service: str, metric: str) -> str:
        return f'synthetic:{metric}{{service="{service}"}}'


class SyntheticLogSource(LogSource):
    def __init__(self, env: SimulatedEnvironment) -> None:
        self.env = env

    async def fetch(self, start: datetime, end: datetime, services: list[str] | None = None) -> list[LogRecord]:
        return self.env.logs(start, end, services)


class SyntheticDeploymentSource(DeploymentSource):
    def __init__(self, env: SimulatedEnvironment) -> None:
        self.env = env

    async def recent(self, since: datetime) -> list[dict[str, Any]]:
        return [
            {"service": d.service, "version": d.version, "previous_version": d.previous_version,
             "deployed_at": d.deployed_at, "status": d.status, "deployed_by": d.deployed_by}
            for d in self.env.recent_deployments(since)
        ]


class SyntheticInfraBackend(InfraBackend):
    def __init__(self, env: SimulatedEnvironment) -> None:
        self.env = env

    async def apply(self, action_id: str, target: str, params: dict[str, Any]) -> dict[str, Any]:
        return self.env.apply_action(action_id, target, params)

    async def health(self, service: str) -> dict[str, Any]:
        return self.env.health(service)

    async def db_connectivity(self, service: str) -> dict[str, Any]:
        return self.env.db_connectivity(service)


def synthetic_telemetry(env: SimulatedEnvironment) -> Telemetry:
    return Telemetry(
        mode="synthetic",
        metrics=SyntheticMetricsSource(env),
        logs=SyntheticLogSource(env),
        deployments=SyntheticDeploymentSource(env),
        infra=SyntheticInfraBackend(env),
    )
