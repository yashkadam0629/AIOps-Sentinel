"""Interfaces through which agents read telemetry and act on infrastructure.

Agents depend only on these interfaces, so the same agent code investigates live
(Prometheus + log files + Docker), synthetic (in-process simulator) and replayed
incidents. They can't tell which one they are looking at.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from backend.schemas.agent_schema import LogRecord, MetricPoint


class MetricsSource(ABC):
    mode: str = "base"

    @abstractmethod
    def now(self) -> datetime:
        """Current time as seen by this source (virtual in synthetic mode)."""

    @abstractmethod
    async def snapshot(self, services: list[str]) -> dict[str, dict[str, float]]:
        """Latest value of every canonical metric per service."""

    @abstractmethod
    async def series(self, service: str, metric: str, start: datetime, end: datetime) -> list[MetricPoint]:
        """Samples at the source's native step between start and end."""

    async def recent_series(self, service: str, metric: str, minutes: int) -> list[MetricPoint]:
        end = self.now()
        return await self.series(service, metric, end - timedelta(minutes=minutes), end)

    @abstractmethod
    async def wait(self, seconds: float) -> None:
        """Let time pass (real sleep when live, instant clock advance when synthetic)."""

    def describe_query(self, service: str, metric: str) -> str:
        """Human-readable pointer used in Evidence.source_ref."""
        return f"{self.mode}:{service}:{metric}"


class LogSource(ABC):
    @abstractmethod
    async def fetch(self, start: datetime, end: datetime, services: list[str] | None = None) -> list[LogRecord]:
        ...


class DeploymentSource(ABC):
    @abstractmethod
    async def recent(self, since: datetime) -> list[dict[str, Any]]:
        """[{service, version, previous_version, deployed_at, status}]"""


class InfraBackend(ABC):
    """Executes allow-listed operations. Only remediation/actions.py calls `apply`."""

    @abstractmethod
    async def apply(self, action_id: str, target: str, params: dict[str, Any]) -> dict[str, Any]:
        """Returns {"ok": bool, "detail": str, ...}."""

    @abstractmethod
    async def health(self, service: str) -> dict[str, Any]:
        ...

    @abstractmethod
    async def db_connectivity(self, service: str) -> dict[str, Any]:
        ...


@dataclass
class Telemetry:
    """Everything one investigation needs, bundled per run mode."""

    mode: str
    metrics: MetricsSource
    logs: LogSource
    deployments: DeploymentSource
    infra: InfraBackend
