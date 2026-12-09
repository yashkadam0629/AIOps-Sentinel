"""Live sources: Prometheus metrics, ShopStack JSON log files, the deployments
table, and real recovery operations (Docker + ShopStack admin endpoints)."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from backend.config import get_settings
from backend.database import get_session_factory
from backend.infrastructure import health_checker
from backend.infrastructure.docker_manager import get_docker_manager
from backend.infrastructure.prometheus_client import PrometheusClient
from backend.models import Deployment, Service
from backend.models.enums import DeploymentStatus
from backend.schemas.agent_schema import LogRecord, MetricPoint
from backend.simulation.topology import DEFAULT_TOPOLOGY
from backend.sources.base import DeploymentSource, InfraBackend, LogSource, MetricsSource, Telemetry
from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)

ERRORS = 'status=~"5..|401"'
QUERIES: dict[str, str] = {
    "error_rate_pct": (f'100 * sum(rate(shop_http_requests_total{{service="{{s}}",{ERRORS}}}[1m])) '
                       '/ clamp_min(sum(rate(shop_http_requests_total{service="{s}"}[1m])), 0.001)'),
    "latency_p95_ms": ('1000 * histogram_quantile(0.95, sum by (le) '
                       '(rate(shop_http_request_duration_seconds_bucket{service="{s}"}[1m])))'),
    "request_rate_rps": 'sum(rate(shop_http_requests_total{service="{s}"}[1m]))',
    "cpu_pct": 'max(shop_process_cpu_percent{service="{s}"})',
    "memory_pct": 'max(shop_process_memory_percent{service="{s}"})',
    "disk_pct": 'max(shop_disk_used_percent{service="{s}"})',
    "db_pool_used_pct": '100 * max(shop_db_pool_in_use{service="{s}"}) / clamp_min(max(shop_db_pool_size{service="{s}"}), 1)',
    "availability": 'max(up{job="{s}"})',
}
# The database is observed through the services that use it.
DB_QUERIES: dict[str, str] = {
    "availability": "max(shop_db_up)",
    "latency_p95_ms": "min(shop_db_ping_ms)",
}


def _query(service: str, metric: str) -> str | None:
    if service == "shop-db":
        q = DB_QUERIES.get(metric)
        return q
    template = QUERIES.get(metric)
    return template.replace("{s}", service) if template else None


class PrometheusMetricsSource(MetricsSource):
    mode = "live"

    def __init__(self, client: PrometheusClient | None = None, step_seconds: int = 15) -> None:
        self.client = client or PrometheusClient()
        self.step = step_seconds

    def now(self) -> datetime:
        return utcnow()

    async def snapshot(self, services: list[str]) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for service in services:
            values: dict[str, float] = {}
            for metric in QUERIES:
                q = _query(service, metric)
                if not q:
                    continue
                result = await self.client.query(q)
                value = _first_value(result)
                if value is not None:
                    values[metric] = value
            out[service] = values
        return out

    async def series(self, service: str, metric: str, start: datetime, end: datetime) -> list[MetricPoint]:
        q = _query(service, metric)
        if not q:
            return []
        result = await self.client.query_range(q, start, end, self.step)
        if not result:
            return []
        points = []
        for ts, raw in result[0].get("values", []):
            value = float(raw)
            if math.isnan(value) or math.isinf(value):
                continue
            points.append(MetricPoint(ts=datetime.fromtimestamp(float(ts), tz=timezone.utc), value=value))
        return points

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def describe_query(self, service: str, metric: str) -> str:
        return f"promql:{_query(service, metric) or metric}"


def _first_value(result: list[dict[str, Any]]) -> float | None:
    if not result:
        return None
    try:
        value = float(result[0]["value"][1])
    except (KeyError, IndexError, ValueError):
        return None
    return None if math.isnan(value) or math.isinf(value) else value


class FileLogSource(LogSource):
    """Reads ShopStack's JSON-lines logs from the shared volume (data/shopstack-logs)."""

    def __init__(self, directory: str | Path | None = None, max_bytes: int = 8 * 1024 * 1024) -> None:
        self.directory = Path(directory or get_settings().shopstack_log_dir)
        self.max_bytes = max_bytes

    async def fetch(self, start: datetime, end: datetime, services: list[str] | None = None) -> list[LogRecord]:
        return await asyncio.to_thread(self._read, start, end, services)

    def _read(self, start: datetime, end: datetime, services: list[str] | None) -> list[LogRecord]:
        records: list[LogRecord] = []
        if not self.directory.exists():
            return records
        for path in sorted(self.directory.glob("*.log")):
            service = path.stem
            if services and service not in services:
                continue
            size = path.stat().st_size
            with path.open("rb") as fh:
                if size > self.max_bytes:
                    fh.seek(size - self.max_bytes)
                    fh.readline()  # skip a partial line
                offset = fh.tell()
                for line_no, raw in enumerate(fh):
                    try:
                        item = json.loads(raw)
                        ts = datetime.fromisoformat(item["ts"].replace("Z", "+00:00"))
                    except (ValueError, KeyError):
                        continue
                    if start <= ts <= end:
                        level = item.get("level", "INFO")
                        records.append(LogRecord(
                            id=f"{service}-{offset}-{line_no}", ts=ts, service=item.get("service", service),
                            level=level if level in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"} else "INFO",
                            message=str(item.get("message", ""))[:2000], logger=item.get("logger", "app")))
        records.sort(key=lambda r: r.ts)
        return records


class DbDeploymentSource(DeploymentSource):
    async def recent(self, since: datetime) -> list[dict[str, Any]]:
        async with get_session_factory()() as session:
            rows = (await session.execute(
                select(Deployment, Service.name).join(Service, Service.id == Deployment.service_id)
                .where(Deployment.deployed_at >= since).order_by(Deployment.deployed_at))).all()
        return [{"service": name, "version": d.version, "previous_version": d.previous_version,
                 "deployed_at": d.deployed_at, "status": d.status.value, "deployed_by": d.deployed_by}
                for d, name in rows]


async def record_deployment(service: str, version: str, previous: str | None, status: DeploymentStatus,
                            by: str, summary: str) -> None:
    async with get_session_factory()() as session:
        svc = await session.scalar(select(Service).where(Service.name == service))
        if svc is None:
            return
        session.add(Deployment(service_id=svc.id, version=version, previous_version=previous, deployed_at=utcnow(),
                               deployed_by=by, status=status, change_summary=summary))
        await session.commit()


class LiveInfraBackend(InfraBackend):
    def __init__(self, metrics: PrometheusMetricsSource) -> None:
        self.metrics = metrics

    async def _admin(self, service: str, path: str) -> dict[str, Any]:
        base = health_checker.admin_base(service)
        if base is None:
            return {"ok": False, "detail": f"{service} has no admin endpoint"}
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(f"{base}{path}")
            if response.status_code >= 400:
                return {"ok": False, "detail": f"{service} returned HTTP {response.status_code}"}
            return {"ok": True, **response.json()}
        except httpx.HTTPError as exc:
            return {"ok": False, "detail": f"{service} unreachable: {type(exc).__name__}"}

    async def apply(self, action_id: str, target: str, params: dict[str, Any]) -> dict[str, Any]:
        if action_id == "clear_app_cache":
            return await self._admin(target, "/admin/cache/clear")
        if action_id == "reset_db_pool":
            return await self._admin(target, "/admin/db-pool/reset")
        if action_id == "run_recovery_script":
            return await self._admin(target, f"/admin/scripts/{params['script']}")
        if action_id == "scale_service":
            workers = int(params.get("replicas", 3)) * 4
            return await self._admin(target, f"/admin/workers/{workers}")
        if action_id == "restart_container":
            info = DEFAULT_TOPOLOGY.services.get(target)
            if info is None or not info.container_name:
                return {"ok": False, "detail": f"no container known for {target}"}
            return await get_docker_manager().restart(info.container_name)
        if action_id == "rollback_deployment":
            recent = await DbDeploymentSource().recent(utcnow() - timedelta(days=30))
            mine = [d for d in recent if d["service"] == target and d["status"] != "rolled_back"]
            if not mine or not mine[-1]["previous_version"]:
                return {"ok": False, "detail": f"no previous version recorded for {target}"}
            current, previous = mine[-1]["version"], mine[-1]["previous_version"]
            result = await self._admin(target, f"/admin/version/{previous}")
            if result.get("ok"):
                await record_deployment(target, previous, current, DeploymentStatus.ROLLED_BACK, "aiops-sentinel",
                                        f"Rollback from {current}")
            return result
        return {"ok": False, "detail": f"{action_id} is not supported in live mode"}

    async def health(self, service: str) -> dict[str, Any]:
        probe = await health_checker.check(service)
        try:
            snap = (await self.metrics.snapshot([service])).get(service, {})
        except Exception:
            snap = {}  # Prometheus unavailable: fall back to the HTTP probe alone
        error_rate = snap.get("error_rate_pct", 0.0)
        healthy = bool(probe.get("reachable")) and probe.get("status_code") == 200 and error_rate < 50
        if service == "shop-db":
            healthy = snap.get("availability", 0) >= 1
        return {"healthy": healthy, "error_rate_pct": round(error_rate, 2),
                "latency_p95_ms": round(snap.get("latency_p95_ms", 0.0), 1), "version": probe.get("version"),
                "flags": probe.get("flags", [])}

    async def db_connectivity(self, service: str) -> dict[str, Any]:
        client = self.metrics.client
        up = _first_value(await client.query(f'max(shop_db_up{{service="{service}"}})'))
        any_up = _first_value(await client.query("max(shop_db_up)"))
        pool = _first_value(await client.query(_query(service, "db_pool_used_pct") or "vector(0)")) or 0.0
        if pool >= 95:
            return {"ok": False, "detail": f"connection checkout timed out; pool {pool:.0f}% in use",
                    "pool_used_pct": pool, "db_server_healthy": bool(any_up)}
        if up is not None and up < 1:
            return {"ok": False, "detail": f'connect to "shop-db":5432 from {service} failed',
                    "db_server_healthy": bool(any_up and any_up >= 1), "pool_used_pct": pool}
        return {"ok": True, "detail": "SELECT 1 succeeded", "pool_used_pct": pool, "db_server_healthy": True}


def live_telemetry() -> Telemetry:
    metrics = PrometheusMetricsSource()
    return Telemetry(mode="live", metrics=metrics, logs=FileLogSource(), deployments=DbDeploymentSource(),
                     infra=LiveInfraBackend(metrics))


async def shopstack_available() -> bool:
    """True when Prometheus is scraping at least one ShopStack service."""
    try:
        result = await PrometheusClient().query('max(up{job=~"payment-api|orders-api|auth-service"})')
    except Exception:
        return False
    return (_first_value(result) or 0) >= 1
