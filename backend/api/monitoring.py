"""Monitoring Center endpoints: live metrics, service health, dependencies, risk forecasts."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from backend.agents.monitoring_agent import load_rules
from backend.dependencies import SessionDep
from backend.models import Incident, IncidentService, RiskAssessment, Service
from backend.orchestration.runtime import get_runtime
from backend.scheduler import get_scheduler
from backend.security.permissions import Viewer
from backend.services.incident_service import OPEN_STATUSES
from backend.simulation.simulated_services import METRICS
from backend.simulation.topology import DEFAULT_TOPOLOGY, MONITORED_SERVICES

router = APIRouter(prefix="/api/monitoring", tags=["monitoring"])


def _health(values: dict[str, float]) -> str:
    rules = {r["metric"]: r for r in load_rules()["rules"]}
    if values.get("availability", 1) < 1:
        return "down"
    status = "healthy"
    for metric, rule in rules.items():
        v = values.get(metric)
        if v is None or rule["direction"] != "above":
            continue
        levels = sorted(rule["levels"].values())
        if v > levels[-1] or (len(levels) > 1 and v > levels[1]):
            return "critical"
        if v > levels[0]:
            status = "degraded"
    return status


@router.get("/metrics")
async def metrics(_: Viewer, service: str | None = None, metric: str | None = None,
                  minutes: int = Query(30, ge=5, le=720)) -> dict[str, Any]:
    """Time series from the active telemetry (Prometheus when ShopStack is running, otherwise the simulator)."""
    mode = get_scheduler().mode
    telemetry = get_runtime().telemetry(mode)
    services = [service] if service else list(MONITORED_SERVICES)
    metrics_wanted = [metric] if metric else list(METRICS)
    end = telemetry.metrics.now()
    start = end - timedelta(minutes=minutes)
    series: dict[str, dict[str, list[list[Any]]]] = {}
    for svc in services:
        series[svc] = {}
        for m in metrics_wanted:
            points = await telemetry.metrics.series(svc, m, start, end)
            step = max(1, len(points) // 240)  # at most ~240 points per line
            series[svc][m] = [[p.ts.isoformat(), round(p.value, 3)] for p in points[::step]]
    return {"mode": mode, "start": start.isoformat(), "end": end.isoformat(), "series": series}


@router.get("/services")
async def services(session: SessionDep, _: Viewer) -> dict[str, Any]:
    mode = get_scheduler().mode
    telemetry = get_runtime().telemetry(mode)
    snapshot = await telemetry.metrics.snapshot(list(MONITORED_SERVICES))
    open_counts = dict((await session.execute(
        select(Service.name, func.count(Incident.id))
        .join(IncidentService, IncidentService.service_id == Service.id)
        .join(Incident, Incident.id == IncidentService.incident_id)
        .where(Incident.status.in_(list(OPEN_STATUSES))).group_by(Service.name))).all())
    items = []
    for info in DEFAULT_TOPOLOGY.services.values():
        values = snapshot.get(info.name, {})
        items.append({"name": info.name, "display_name": info.display_name, "tier": info.tier,
                      "description": info.description, "monitored": info.monitored,
                      "status": _health(values) if values else "unknown", "metrics": values,
                      "open_incidents": open_counts.get(info.name, 0),
                      "depends_on": DEFAULT_TOPOLOGY.dependencies_of(info.name),
                      "dependents": DEFAULT_TOPOLOGY.dependents_of(info.name)})
    monitored = [i for i in items if i["monitored"]]
    available = sum(1 for i in monitored if i["status"] != "down")
    return {"mode": mode, "time": telemetry.metrics.now().isoformat(), "services": items,
            "availability_pct": round(100 * available / max(len(monitored), 1), 1)}


@router.get("/dependencies")
async def dependencies(_: Viewer, service: str | None = None) -> dict[str, Any]:
    graph = DEFAULT_TOPOLOGY.as_graph()
    if service:
        graph["impact"] = {"service": service, "affected_dependents": DEFAULT_TOPOLOGY.blast_radius(service),
                           "depends_on": DEFAULT_TOPOLOGY.dependencies_of(service)}
    return graph


@router.get("/risks")
async def risks(session: SessionDep, _: Viewer, hours: int = Query(6, ge=1, le=168)) -> list[dict[str, Any]]:
    from backend.utils.helpers import utcnow

    rows = (await session.execute(
        select(RiskAssessment, Service.name).join(Service, Service.id == RiskAssessment.service_id)
        .where(RiskAssessment.created_at >= utcnow() - timedelta(hours=hours))
        .order_by(RiskAssessment.created_at.desc()))).all()
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for r, name in rows:
        key = (name, r.metric)
        if key not in latest:
            latest[key] = {"service": name, "metric": r.metric, "risk_level": r.risk_level.value,
                           "eta_low": r.eta_low.isoformat() if r.eta_low else None,
                           "eta_high": r.eta_high.isoformat() if r.eta_high else None, "method": r.method,
                           "recommendation": r.recommendation, "details": r.details,
                           "assessed_at": r.created_at.isoformat()}
    return list(latest.values())


@router.get("/mode")
async def mode(_: Viewer) -> dict[str, Any]:
    scheduler = get_scheduler()
    return {"mode": scheduler.mode, "last_run": scheduler.last_run}
