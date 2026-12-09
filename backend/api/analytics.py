"""Analytics and performance endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from backend.dependencies import SessionDep
from backend.llm.usage import estimate_cost
from backend.models import (
    AgentExecution,
    Incident,
    IncidentService,
    LLMUsage,
    RemediationAction,
    Service,
    SimulationRun,
)
from backend.models.enums import ActionStatus, ExecutionStatus, IncidentStatus, Severity
from backend.security.permissions import Viewer
from backend.services.incident_service import OPEN_STATUSES
from backend.utils.helpers import utcnow

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@router.get("/overview")
async def overview(session: SessionDep, _: Viewer) -> dict[str, Any]:
    total = await session.scalar(select(func.count()).select_from(Incident)) or 0
    active = await session.scalar(select(func.count()).select_from(Incident).where(
        Incident.status.in_(list(OPEN_STATUSES)))) or 0
    critical = await session.scalar(select(func.count()).select_from(Incident).where(
        Incident.status.in_(list(OPEN_STATUSES)), Incident.severity == Severity.P1)) or 0
    resolved = await session.scalar(select(func.count()).select_from(Incident).where(
        Incident.status == IncidentStatus.RESOLVED)) or 0
    escalated = await session.scalar(select(func.count()).select_from(Incident).where(
        Incident.status == IncidentStatus.ESCALATED)) or 0
    mttr = await session.scalar(select(func.avg(func.extract("epoch", Incident.resolved_at - Incident.detected_at)))
                                .where(Incident.status == IncidentStatus.RESOLVED))
    mttd = await _mttd(session)
    sims = (await session.execute(select(func.count(), func.count().filter(SimulationRun.matched.is_(True)))
                                  .where(SimulationRun.matched.is_not(None)))).one()
    auto_resolved = await session.scalar(select(func.count(func.distinct(RemediationAction.incident_id))).where(
        RemediationAction.verified.is_(True))) or 0
    return {
        "total_incidents": total, "active_incidents": active, "critical_incidents": critical,
        "resolved_incidents": resolved, "escalated_incidents": escalated,
        "mttr_seconds": round(float(mttr), 1) if mttr is not None else None,
        "mttd_seconds": mttd,
        "diagnosis_accuracy": round(sims[1] / sims[0], 3) if sims[0] else None, "scored_simulations": sims[0],
        "resolved_by_remediation": auto_resolved,
    }


async def _mttd(session: SessionDep) -> float | None:
    """Mean time to detect, measurable only where the fault onset is known (simulations)."""
    rows = (await session.execute(select(SimulationRun.fault_params, Incident.detected_at)
                                  .join(Incident, Incident.id == SimulationRun.incident_id))).all()
    deltas = []
    for params, detected in rows:
        onset = params.get("onset") if params else None
        if onset:
            deltas.append((detected - datetime.fromisoformat(onset)).total_seconds())
    return round(sum(deltas) / len(deltas), 1) if deltas else None


@router.get("/trends")
async def trends(session: SessionDep, _: Viewer, days: int = Query(30, ge=1, le=365)) -> list[dict[str, Any]]:
    since = utcnow() - timedelta(days=days)
    day = func.date_trunc("day", Incident.detected_at)
    rows = (await session.execute(
        select(day.label("day"), func.count(),
               func.count().filter(Incident.severity == Severity.P1),
               func.count().filter(Incident.status == IncidentStatus.RESOLVED),
               func.avg(func.extract("epoch", Incident.resolved_at - Incident.detected_at)))
        .where(Incident.detected_at >= since).group_by(day).order_by(day))).all()
    return [{"day": d.date().isoformat(), "incidents": n, "p1": p1, "resolved": res,
             "mttr_seconds": round(float(m), 1) if m is not None else None} for d, n, p1, res, m in rows]


@router.get("/agents")
async def agents(session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(AgentExecution.agent_name, func.count(),
               func.count().filter(AgentExecution.status == ExecutionStatus.COMPLETED),
               func.avg(AgentExecution.duration_ms), func.avg(AgentExecution.confidence))
        .group_by(AgentExecution.agent_name))).all()
    return [{"agent": a, "executions": n, "success_rate": round(ok / n, 3) if n else None,
             "avg_duration_ms": round(float(ms), 1) if ms is not None else None,
             "avg_confidence": round(float(c), 3) if c is not None else None} for a, n, ok, ms, c in rows]


@router.get("/causes")
async def causes(session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    rows = (await session.execute(select(Incident.root_cause_summary, func.count())
                                  .where(Incident.root_cause_summary.is_not(None))
                                  .group_by(Incident.root_cause_summary).order_by(func.count().desc()).limit(12))).all()
    return [{"root_cause": c, "incidents": n} for c, n in rows]


@router.get("/services")
async def services(session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(Service.name, func.count(IncidentService.incident_id))
        .join(IncidentService, IncidentService.service_id == Service.id)
        .group_by(Service.name).order_by(func.count(IncidentService.incident_id).desc()))).all()
    return [{"service": s, "incidents": n} for s, n in rows]


@router.get("/remediation")
async def remediation(session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    executed = [ActionStatus.SUCCEEDED, ActionStatus.FAILED, ActionStatus.TIMED_OUT]
    rows = (await session.execute(
        select(RemediationAction.action_id, func.count(),
               func.count().filter(RemediationAction.verified.is_(True)),
               func.count().filter(RemediationAction.status == ActionStatus.REJECTED),
               func.count().filter(RemediationAction.auto_executed.is_(True)))
        .where(RemediationAction.status.in_(executed + [ActionStatus.REJECTED]))
        .group_by(RemediationAction.action_id))).all()
    return [{"action": a, "attempts": n, "recovered": ok, "rejected": rej, "automatic": auto,
             "success_rate": round(ok / (n - rej), 3) if n - rej else None} for a, n, ok, rej, auto in rows]


@router.get("/llm-usage")
async def llm_usage(session: SessionDep, _: Viewer, days: int = Query(30, ge=1, le=365)) -> dict[str, Any]:
    since = utcnow() - timedelta(days=days)
    rows = (await session.execute(
        select(LLMUsage.provider, LLMUsage.model, LLMUsage.agent_name, func.count(),
               func.sum(LLMUsage.prompt_tokens), func.sum(LLMUsage.completion_tokens), func.avg(LLMUsage.latency_ms))
        .where(LLMUsage.ts >= since).group_by(LLMUsage.provider, LLMUsage.model, LLMUsage.agent_name))).all()
    items, total_cost, priced = [], 0.0, True
    for provider, model, agent, calls, pt, ct, latency in rows:
        cost = estimate_cost(provider, model, int(pt or 0), int(ct or 0))
        priced = priced and cost is not None
        total_cost += cost or 0.0
        items.append({"provider": provider, "model": model, "agent": agent, "calls": calls,
                      "prompt_tokens": int(pt or 0), "completion_tokens": int(ct or 0),
                      "avg_latency_ms": round(float(latency or 0), 1),
                      "estimated_cost_usd": round(cost, 4) if cost is not None else None})
    return {"days": days, "items": items, "total_tokens": sum(i["prompt_tokens"] + i["completion_tokens"] for i in items),
            "estimated_cost_usd": round(total_cost, 4) if items else 0.0, "all_models_priced": priced,
            "note": "Costs use the prices in backend/rules/pricing.yaml; unpriced models show null."}


@router.get("/severity")
async def severity(session: SessionDep, _: Viewer) -> dict[str, int]:
    rows = (await session.execute(select(Incident.severity, func.count()).group_by(Incident.severity))).all()
    return {s.value: n for s, n in rows}

