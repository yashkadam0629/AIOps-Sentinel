"""Incident endpoints: list, detail, timeline, agent outputs, evidence, decisions, replay, search."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import selectinload

from backend import approval_manager
from backend.dependencies import SessionDep
from backend.main_limiter import limiter
from backend.models import (
    AgentExecution,
    ApprovalRequest,
    EvidenceItem,
    Incident,
    IncidentEvent,
    IncidentReport,
    IncidentService,
    RemediationAction,
    RootCauseAnalysis,
    Service,
    SimulationRun,
)
from backend.models.enums import ApprovalStatus, IncidentStatus, Severity
from backend.orchestration.workflow_manager import get_workflow_manager
from backend.rag.vector_store import get_vector_store
from backend.memory.incident_memory import IncidentMemory
from backend.schemas.incident_schema import (
    DecisionRequest,
    IncidentDetail,
    IncidentList,
    IncidentSummary,
    SimulateRequest,
    SimulateResponse,
    TimelineItem,
)
from backend.security.permissions import Operator, Viewer
from backend.services.incident_service import OPEN_STATUSES, get_incident
from backend.simulation.topology import DEFAULT_TOPOLOGY
from backend.utils.exceptions import ConflictError, NotFoundError

router = APIRouter(prefix="/api/incidents", tags=["incidents"])

SORTS = {
    "detected_at": Incident.detected_at, "severity": Incident.severity, "priority": Incident.priority_score,
    "status": Incident.status, "code": Incident.code,
}


def _with_services(stmt: Select[Any]) -> Select[Any]:
    return stmt.options(selectinload(Incident.services).selectinload(IncidentService.service),
                        selectinload(Incident.primary_service))


def summarize(inc: Incident) -> IncidentSummary:
    services = [link.service.name for link in inc.services if link.service is not None]
    return IncidentSummary(
        id=str(inc.id), code=inc.code, title=inc.title, severity=inc.severity, status=inc.status, mode=inc.mode,
        service=inc.primary_service.name if inc.primary_service else (services[0] if services else None),
        affected_services=services, priority_score=inc.priority_score, detected_at=inc.detected_at,
        resolved_at=inc.resolved_at, resolution_seconds=inc.resolution_seconds,
        root_cause=inc.root_cause_summary, confidence=inc.confidence,
    )


@router.get("", response_model=IncidentList)
async def list_incidents(
    session: SessionDep, _: Viewer,
    status: list[IncidentStatus] | None = Query(default=None),
    severity: list[Severity] | None = Query(default=None),
    service: str | None = None,
    q: str | None = Query(default=None, max_length=100),
    active: bool | None = None,
    sort: Literal["detected_at", "severity", "priority", "status", "code"] = "detected_at",
    order: Literal["asc", "desc"] = "desc",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
) -> IncidentList:
    stmt = select(Incident)
    if status:
        stmt = stmt.where(Incident.status.in_(status))
    if active is True:
        stmt = stmt.where(Incident.status.in_(list(OPEN_STATUSES)))
    if severity:
        stmt = stmt.where(Incident.severity.in_(severity))
    if service:
        stmt = stmt.where(Incident.services.any(IncidentService.service.has(Service.name == service)))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Incident.title.ilike(like), Incident.code.ilike(like),
                              Incident.root_cause_summary.ilike(like), Incident.description.ilike(like)))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    column = SORTS[sort]
    stmt = stmt.order_by(column.asc() if order == "asc" else column.desc(), Incident.detected_at.desc())
    rows = (await session.scalars(_with_services(stmt).offset((page - 1) * page_size).limit(page_size))).all()
    return IncidentList(items=[summarize(r) for r in rows], total=total, page=page, page_size=page_size)


@router.post("/simulate", response_model=SimulateResponse, status_code=202)
@limiter.limit("10/minute")
async def simulate(request: Request, body: SimulateRequest, _: Operator) -> SimulateResponse:
    from backend.api.simulation import start_simulation

    return await start_simulation(body)


@router.get("/search")
async def similar_incidents(_: Viewer, q: str = Query(min_length=3, max_length=500), k: int = Query(5, ge=1, le=20)
                            ) -> list[dict[str, Any]]:
    """Natural-language search over incident memory ("incidents involving database connection exhaustion")."""
    hits = await IncidentMemory(get_vector_store()).similar(q, k=k)
    return [h.model_dump(mode="json") for h in hits]


@router.get("/{incident_id}", response_model=IncidentDetail)
async def incident_detail(incident_id: str, session: SessionDep, _: Viewer) -> IncidentDetail:
    inc = await get_incident(session, incident_id)
    inc = (await session.scalars(_with_services(select(Incident).where(Incident.id == inc.id))
                                 .options(selectinload(Incident.alerts)))).one()
    rcas = (await session.scalars(select(RootCauseAnalysis).where(RootCauseAnalysis.incident_id == inc.id)
                                  .order_by(RootCauseAnalysis.round))).all()
    actions = (await session.scalars(select(RemediationAction).where(RemediationAction.incident_id == inc.id)
                                     .order_by(RemediationAction.created_at))).all()
    approvals = (await session.scalars(select(ApprovalRequest).where(ApprovalRequest.incident_id == inc.id)
                                       .options(selectinload(ApprovalRequest.action),
                                                selectinload(ApprovalRequest.decided_by))
                                       .order_by(ApprovalRequest.requested_at))).all()
    report_id = await session.scalar(select(IncidentReport.id).where(IncidentReport.incident_id == inc.id))
    sim = await session.scalar(select(SimulationRun).where(SimulationRun.incident_id == inc.id))
    base = summarize(inc)
    workflow: dict[str, Any] = {}
    if inc.graph_thread_id:
        try:
            state = await get_workflow_manager().state(inc.graph_thread_id)
            values = state["values"]
            workflow = {"next": state["next"], "waiting_for_approval": bool(state["interrupts"]),
                        "status": values.get("status"), "escalation_reason": values.get("escalation_reason"),
                        "monitoring": values.get("alert"), "anomalies": values.get("anomalies"),
                        "logs": values.get("logs"), "knowledge": values.get("knowledge"), "rca": values.get("rca"),
                        "plan": values.get("plan"), "verification": values.get("verification"),
                        "diagnostics": values.get("diagnostics", []), "executions": values.get("executions", []),
                        "decisions": values.get("decisions", []), "counters": values.get("counters", {}),
                        "errors": values.get("errors", [])}
        except Exception as exc:  # workflow engine unavailable: detail still works from the database
            workflow = {"error": f"workflow state unavailable: {type(exc).__name__}"}
    from backend.sources.live import DbDeploymentSource

    deployments = [d for d in await DbDeploymentSource().recent(inc.detected_at - timedelta(hours=2))
                   if d["service"] in base.affected_services and d["deployed_at"] <= inc.detected_at]
    return IncidentDetail(
        **base.model_dump(), description=inc.description, incident_type=inc.incident_type,
        correlation_key=inc.correlation_key,
        alerts=[{"service": a.service_name, "rule": a.rule, "metric": a.metric, "value": a.value,
                 "threshold": a.threshold, "observed_at": a.observed_at.isoformat()} for a in inc.alerts],
        root_cause_analyses=[{"round": r.round, "primary_cause": r.primary_cause, "confidence": r.confidence,
                              "sufficient_evidence": r.sufficient_evidence, "ranked": r.ranked_hypotheses,
                              "supporting": r.supporting_evidence, "contradicting": r.contradicting_evidence,
                              "missing": r.missing_information, "recommended": r.recommended_actions,
                              "summary": r.investigation_summary, "created_at": r.created_at.isoformat()}
                             for r in rcas],
        actions=[{"id": str(a.id), "action_id": a.action_id, "tier": a.tier.value, "target": a.target_service,
                  "params": a.params, "status": a.status.value, "auto": a.auto_executed, "attempts": a.attempts,
                  "verified": a.verified, "detail": a.result.get("detail"), "approved_by": a.result.get("approved_by"),
                  "executed_at": a.executed_at.isoformat() if a.executed_at else None} for a in actions],
        approvals=[_approval_dict(a) for a in approvals],
        report_id=str(report_id) if report_id else None, workflow=workflow,
        simulation={"scenario": sim.scenario, "matched": sim.matched, "expected_cause": sim.expected_cause
                    if sim.matched is not None else "hidden until the investigation ends",
                    "diagnosed_cause": sim.diagnosed_cause} if sim else None,
        dependency_impact=sorted({s for svc in base.affected_services for s in DEFAULT_TOPOLOGY.blast_radius(svc)}
                                 - set(base.affected_services)),
        recent_deployments=[{**d, "deployed_at": d["deployed_at"].isoformat()} for d in deployments],
    )


def _approval_dict(a: ApprovalRequest) -> dict[str, Any]:
    return {"id": str(a.id), "status": a.status.value, "required_role": a.required_role, "rationale": a.rationale,
            "risks": a.risks, "expected_outcome": a.expected_outcome, "evidence_keys": a.evidence_keys,
            "requested_at": a.requested_at.isoformat(),
            "decided_at": a.decided_at.isoformat() if a.decided_at else None,
            "decided_by": a.decided_by.email if a.decided_by else None, "comment": a.comment,
            "action": {"action_id": a.action.action_id, "tier": a.action.tier.value, "target": a.action.target_service,
                       "params": a.action.params} if a.action else None}


@router.get("/{incident_id}/timeline", response_model=list[TimelineItem])
async def timeline(incident_id: str, session: SessionDep, _: Viewer, since: int = 0) -> list[TimelineItem]:
    inc = await get_incident(session, incident_id)
    rows = (await session.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == inc.id,
                                                              IncidentEvent.seq > since)
                                  .order_by(IncidentEvent.seq))).all()
    return [TimelineItem(seq=r.seq, ts=r.ts, agent=r.agent, event_type=r.event_type, summary=r.summary,
                         payload=r.payload) for r in rows]


@router.get("/{incident_id}/agents")
async def agent_runs(incident_id: str, session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    inc = await get_incident(session, incident_id)
    rows = (await session.scalars(select(AgentExecution).where(AgentExecution.incident_id == inc.id)
                                  .order_by(AgentExecution.started_at))).all()
    return [{"agent": r.agent_name, "status": r.status.value, "attempt": r.attempt,
             "started_at": r.started_at.isoformat(), "duration_ms": r.duration_ms, "confidence": r.confidence,
             "summary": r.summary, "error": r.error, "output": r.output_data} for r in rows]


@router.get("/{incident_id}/evidence")
async def evidence(incident_id: str, session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    inc = await get_incident(session, incident_id)
    rows = (await session.scalars(select(EvidenceItem).where(EvidenceItem.incident_id == inc.id)
                                  .order_by(EvidenceItem.observed_at))).all()
    return [{"key": r.evidence_key, "kind": r.kind.value, "produced_by": r.produced_by, "source_ref": r.source_ref,
             "content": r.content, "signals": r.data.get("signals", []), "service": r.data.get("service"),
             "weight": r.weight, "is_current": r.is_current, "observed_at": r.observed_at.isoformat()} for r in rows]


async def _pending(session: SessionDep, incident_id: str) -> ApprovalRequest:
    inc = await get_incident(session, incident_id)
    request = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.incident_id == inc.id,
                                                                 ApprovalRequest.status == ApprovalStatus.PENDING))
    if request is None:
        raise NotFoundError("No pending approval for this incident")
    return request


@router.post("/{incident_id}/approve")
async def approve(incident_id: str, body: DecisionRequest, session: SessionDep, user: Operator) -> dict[str, Any]:
    request = await _pending(session, incident_id)
    decided = await approval_manager.decide(request.id, user, "approved", body.comment)
    return {"approval_id": str(decided.id), "status": "approved"}


@router.post("/{incident_id}/reject")
async def reject(incident_id: str, body: DecisionRequest, session: SessionDep, user: Operator) -> dict[str, Any]:
    request = await _pending(session, incident_id)
    decided = await approval_manager.decide(request.id, user, "rejected", body.comment)
    return {"approval_id": str(decided.id), "status": "rejected"}


@router.post("/{incident_id}/replay", status_code=202)
async def replay(incident_id: str, session: SessionDep, _: Operator) -> dict[str, Any]:
    from backend.services.replay_service import replay_incident

    inc = await get_incident(session, incident_id)
    if inc.status in OPEN_STATUSES:
        raise ConflictError("Wait until the incident is closed before replaying it")
    return await replay_incident(session, inc)


@router.get("/{incident_id}/report")
async def incident_report(incident_id: str, session: SessionDep, _: Viewer) -> dict[str, Any]:
    inc = await get_incident(session, incident_id)
    report = await session.scalar(select(IncidentReport).where(IncidentReport.incident_id == inc.id))
    if report is None:
        raise NotFoundError("Report not generated yet")
    return {"id": str(report.id), **report.report}


__all__ = ["router", "summarize", "uuid"]
