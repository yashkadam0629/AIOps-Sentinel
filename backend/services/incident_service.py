"""Persistence for the incident lifecycle.

The workflow nodes call these functions; each opens its own short transaction,
so a crash in one step never leaves half-written state from another.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session_factory
from backend.events.event_bus import AgentEvent
from backend.memory.incident_memory import IncidentMemory, IncidentMemoryRecord
from backend.models import (
    AgentExecution,
    ApprovalRequest,
    AuditLog,
    EvidenceItem,
    Incident,
    IncidentAlert,
    IncidentEvent,
    IncidentReport,
    IncidentService,
    RemediationAction,
    RootCauseAnalysis,
    Service,
    SimulationRun,
)
from backend.models.enums import (
    ActionStatus,
    ActorType,
    ApprovalStatus,
    EvidenceKind,
    ExecutionStatus,
    IncidentStatus,
    RunMode,
    ServiceImpact,
    Severity,
)
from backend.rag.vector_store import VectorStore
from backend.schemas.agent_schema import (
    ActionProposal,
    Evidence,
    ExecutionResult,
    IncidentAlert as AlertSchema,
    IncidentReportData,
    RootCauseOutput,
)
from backend.services.cause_catalog import CAUSES
from backend.utils.exceptions import NotFoundError
from backend.utils.helpers import incident_code, utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)

OPEN_STATUSES = {IncidentStatus.DETECTED, IncidentStatus.INVESTIGATING, IncidentStatus.AWAITING_DIAGNOSTICS,
                 IncidentStatus.AWAITING_APPROVAL, IncidentStatus.REMEDIATING, IncidentStatus.VERIFYING}

_event_locks: dict[str, asyncio.Lock] = {}


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


# ------------------------------------------------------------------ incidents
async def find_open_duplicate(correlation_key: str | None, services: list[str]) -> Incident | None:
    """An open incident with the same correlation key or overlapping services (incident correlation)."""
    if not correlation_key:
        return None
    async with get_session_factory()() as session:
        rows = (await session.scalars(
            select(Incident).where(Incident.status.in_(list(OPEN_STATUSES))).order_by(Incident.detected_at.desc())
        )).all()
        for inc in rows:
            if inc.correlation_key == correlation_key:
                return inc
            primary = correlation_key.split(":")[0]
            if inc.correlation_key and inc.correlation_key.split(":")[0] == primary:
                return inc
        return None


async def create_incident(incident_id: str, thread_id: str, alert: AlertSchema, mode: str,
                          priority_score: float) -> Incident:
    year = utcnow().year
    for attempt in range(5):
        async with get_session_factory()() as session:
            count = await session.scalar(select(func.count()).select_from(Incident).where(
                Incident.code.like(f"INC-{year}-%")))
            code = incident_code(year, (count or 0) + 1 + attempt)
            services = {s.name: s for s in (await session.scalars(select(Service))).all()}
            primary = services.get(alert.service or "")
            title = _title(alert)
            incident = Incident(
                id=_uuid(incident_id), code=code, title=title, description=alert.description,
                incident_type=alert.incident_type or "UNKNOWN", severity=alert.severity or Severity.P3,
                status=IncidentStatus.INVESTIGATING, mode=RunMode(mode), priority_score=priority_score,
                correlation_key=alert.correlation_key, primary_service_id=primary.id if primary else None,
                graph_thread_id=thread_id, detected_at=alert.timestamp,
            )
            session.add(incident)
            for name in alert.affected_services:
                svc = services.get(name)
                if svc:
                    session.add(IncidentService(incident_id=incident.id, service_id=svc.id,
                                                impact=ServiceImpact.PRIMARY if name == alert.service
                                                else ServiceImpact.AFFECTED))
            for b in alert.breaches:
                session.add(IncidentAlert(incident_id=incident.id, service_name=b.service, rule=b.rule,
                                          metric=b.metric, value=b.value, threshold=b.threshold,
                                          observed_at=b.observed_at))
            try:
                await session.commit()
                return incident
            except IntegrityError:
                await session.rollback()
    raise RuntimeError("could not allocate an incident code")


def _title(alert: AlertSchema) -> str:
    names = {
        "HTTP_500_SPIKE": "HTTP 5xx spike", "HIGH_LATENCY": "High latency", "HIGH_CPU": "High CPU",
        "MEMORY_EXHAUSTION": "Memory exhaustion", "DISK_EXHAUSTION": "Disk space exhaustion",
        "DB_POOL_EXHAUSTION": "DB pool saturation", "SERVICE_UNAVAILABLE": "Service unavailable",
    }
    return f"{names.get(alert.incident_type or '', alert.incident_type or 'Incident')} on {alert.service}"


async def attach_alert_to(incident_id: str, alert: AlertSchema) -> None:
    async with get_session_factory()() as session:
        for b in alert.breaches:
            session.add(IncidentAlert(incident_id=_uuid(incident_id), service_name=b.service, rule=b.rule,
                                      metric=b.metric, value=b.value, threshold=b.threshold,
                                      observed_at=b.observed_at))
        await session.commit()


async def set_status(incident_id: str, status: IncidentStatus, **fields: Any) -> None:
    async with get_session_factory()() as session:
        incident = await session.get(Incident, _uuid(incident_id))
        if incident is None:
            return
        incident.status = status
        for key, value in fields.items():
            setattr(incident, key, value)
        if status == IncidentStatus.RESOLVED and incident.resolved_at is None:
            incident.resolved_at = fields.get("resolved_at") or utcnow()
        await session.commit()


async def get_incident(session: AsyncSession, incident_id: str | uuid.UUID) -> Incident:
    try:
        key = _uuid(incident_id)
        incident = await session.get(Incident, key)
    except ValueError:
        incident = await session.scalar(select(Incident).where(Incident.code == str(incident_id)))
    if incident is None:
        raise NotFoundError(f"Incident {incident_id} not found")
    return incident


# ------------------------------------------------------------------ evidence / analysis
async def save_evidence(incident_id: str, items: list[Evidence]) -> None:
    if not items:
        return
    async with get_session_factory()() as session:
        existing = set((await session.scalars(select(EvidenceItem.evidence_key).where(
            EvidenceItem.incident_id == _uuid(incident_id)))).all())
        for e in items:
            if e.key in existing:
                continue
            session.add(EvidenceItem(
                incident_id=_uuid(incident_id), evidence_key=e.key, kind=EvidenceKind(e.kind),
                produced_by=e.produced_by, source_ref=e.source_ref[:500], content=e.content,
                data={"signals": e.signals, "service": e.service, **e.data}, weight=e.weight,
                is_current=e.is_current, observed_at=e.observed_at,
            ))
        await session.commit()


async def save_rca(incident_id: str, rca: RootCauseOutput, round_number: int) -> None:
    async with get_session_factory()() as session:
        session.add(RootCauseAnalysis(
            incident_id=_uuid(incident_id), round=round_number, primary_cause=rca.primary_cause,
            confidence=rca.confidence, sufficient_evidence=rca.sufficient_evidence,
            ranked_hypotheses=[h.model_dump(mode="json") for h in rca.ranked[:6]],
            supporting_evidence=rca.supporting_evidence[:40], contradicting_evidence=rca.contradicting_evidence[:40],
            missing_information=rca.missing_information, recommended_actions=rca.recommended_actions,
            investigation_summary=rca.investigation_summary,
        ))
        incident = await session.get(Incident, _uuid(incident_id))
        if incident is not None:
            incident.root_cause_summary = rca.primary_cause[:300]
            incident.confidence = rca.confidence
        await session.commit()


# ------------------------------------------------------------------ remediation / approvals
async def save_proposal(incident_id: str, proposal: ActionProposal) -> uuid.UUID:
    async with get_session_factory()() as session:
        row = await session.scalar(select(RemediationAction).where(
            RemediationAction.incident_id == _uuid(incident_id),
            RemediationAction.result["proposal_id"].astext == proposal.proposal_id))
        if row is None:
            row = RemediationAction(
                incident_id=_uuid(incident_id), action_id=proposal.action_id, tier=proposal.tier,
                target_service=proposal.target_service, params=proposal.params,
                status=ActionStatus.PENDING_APPROVAL if proposal.requires_approval else ActionStatus.APPROVED,
                auto_executed=not proposal.requires_approval, result={"proposal_id": proposal.proposal_id},
            )
            session.add(row)
            await session.commit()
        return row.id


async def create_approval_request(incident_id: str, proposal: ActionProposal, thread_id: str,
                                  required_role: str) -> tuple[ApprovalRequest, bool]:
    """Idempotent: returns (request, created). The approval node re-runs on resume."""
    action_row_id = await save_proposal(incident_id, proposal)
    async with get_session_factory()() as session:
        existing = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.action_ref == action_row_id))
        if existing is not None:
            return existing, False
        request = ApprovalRequest(
            incident_id=_uuid(incident_id), action_ref=action_row_id, required_role=required_role,
            rationale=proposal.rationale, risks=proposal.risks, expected_outcome=proposal.expected_outcome,
            evidence_keys=proposal.evidence_keys, status=ApprovalStatus.PENDING, requested_at=utcnow(),
            graph_thread_id=thread_id,
        )
        session.add(request)
        await session.commit()
        return request, True


async def record_execution(incident_id: str, proposal: ActionProposal, result: ExecutionResult) -> None:
    action_row_id = await save_proposal(incident_id, proposal)
    status_map = {"succeeded": ActionStatus.SUCCEEDED, "failed": ActionStatus.FAILED,
                  "timed_out": ActionStatus.TIMED_OUT, "rolled_back": ActionStatus.ROLLED_BACK}
    async with get_session_factory()() as session:
        row = await session.get(RemediationAction, action_row_id)
        if row is not None:
            row.status = status_map.get(result.status, ActionStatus.FAILED)
            row.attempts = result.attempts
            row.executed_at = result.started_at
            row.finished_at = result.finished_at
            row.result = {"proposal_id": proposal.proposal_id, "detail": result.detail,
                          "approved_by": result.approved_by, "output": result.output}
        await session.commit()


async def mark_action_verified(incident_id: str, proposal_id: str, verified: bool) -> None:
    async with get_session_factory()() as session:
        row = await session.scalar(select(RemediationAction).where(
            RemediationAction.incident_id == _uuid(incident_id),
            RemediationAction.result["proposal_id"].astext == proposal_id))
        if row is not None:
            row.verified = verified
            await session.commit()


async def mark_action_rejected(incident_id: str, proposal_id: str) -> None:
    async with get_session_factory()() as session:
        row = await session.scalar(select(RemediationAction).where(
            RemediationAction.incident_id == _uuid(incident_id),
            RemediationAction.result["proposal_id"].astext == proposal_id))
        if row is not None:
            row.status = ActionStatus.REJECTED
            await session.commit()


# ------------------------------------------------------------------ reports / memory
async def save_report(incident_id: str, report: IncidentReportData, html: str, pdf_path: str | None) -> str:
    async with get_session_factory()() as session:
        row = await session.scalar(select(IncidentReport).where(IncidentReport.incident_id == _uuid(incident_id)))
        payload = report.model_dump(mode="json")
        if row is None:
            row = IncidentReport(incident_id=_uuid(incident_id), title=report.title, report=payload, html=html,
                                 pdf_path=pdf_path, generated_at=report.generated_at)
            session.add(row)
        else:
            row.report, row.html, row.pdf_path, row.generated_at = payload, html, pdf_path, report.generated_at
        await session.commit()
        return str(row.id)


async def remember_incident(store: VectorStore, report: IncidentReportData, rca: RootCauseOutput | None,
                            error_patterns: list[str], outcome: str) -> None:
    cause = CAUSES.get(rca.primary_cause_id) if rca else None
    await IncidentMemory(store).remember(IncidentMemoryRecord(
        incident_id=report.incident_id, incident_code=report.incident_code, title=report.title,
        service=(report.affected_services or ["unknown"])[0], severity=report.severity.value,
        error_patterns=error_patterns, root_cause_id=rca.primary_cause_id if rca else "unknown",
        root_cause=report.root_cause, actions=report.actions_executed, outcome=outcome,
        resolution_seconds=report.resolution_seconds,
        preventive=list(cause.preventive) if cause else report.preventive_recommendations,
    ))


async def rebuild_incident_memory(session: AsyncSession, store: VectorStore) -> int:
    reports = (await session.scalars(select(IncidentReport))).all()
    for r in reports:
        data = IncidentReportData.model_validate(r.report)
        await IncidentMemory(store).remember(IncidentMemoryRecord(
            incident_id=data.incident_id, incident_code=data.incident_code, title=data.title,
            service=(data.affected_services or ["unknown"])[0], severity=data.severity.value,
            error_patterns=data.log_findings, root_cause_id="", root_cause=data.root_cause,
            actions=data.actions_executed, outcome=data.status, resolution_seconds=data.resolution_seconds))
    return len(reports)


async def score_simulation(run_id: str | None, rca: RootCauseOutput | None) -> None:
    if not run_id:
        return
    async with get_session_factory()() as session:
        run = await session.get(SimulationRun, _uuid(run_id))
        if run is None:
            return
        run.diagnosed_cause = rca.primary_cause_id if rca else None
        run.diagnosed_confidence = rca.confidence if rca else None
        run.matched = (rca.primary_cause_id == run.expected_cause) if rca else False
        await session.commit()


async def link_simulation(run_id: str | None, incident_id: str) -> None:
    if not run_id:
        return
    async with get_session_factory()() as session:
        run = await session.get(SimulationRun, _uuid(run_id))
        if run is not None:
            run.incident_id = _uuid(incident_id)
            await session.commit()


# ------------------------------------------------------------------ events / executions / audit
async def persist_event(event: AgentEvent) -> None:
    """Event-bus subscriber: writes incident_events with a per-incident sequence number."""
    if not event.incident_id:
        return
    try:
        incident_uuid = _uuid(event.incident_id)
    except ValueError:
        return
    lock = _event_locks.setdefault(event.incident_id, asyncio.Lock())
    async with lock:
        async with get_session_factory()() as session:
            if await session.get(Incident, incident_uuid) is None:
                return  # incident not created yet (detection phase)
            seq = (await session.scalar(select(func.max(IncidentEvent.seq)).where(
                IncidentEvent.incident_id == incident_uuid))) or 0
            event.seq = seq + 1
            session.add(IncidentEvent(incident_id=incident_uuid, seq=seq + 1, agent=event.agent,
                                      event_type=event.event_type, summary=event.summary[:500],
                                      payload={"status": event.status, "evidence_keys": event.evidence_keys,
                                               **event.data},
                                      ts=event.ts))
            await session.commit()


async def record_agent_execution(record: dict[str, Any]) -> None:
    incident_id = record.get("incident_id")
    try:
        incident_uuid = _uuid(incident_id) if incident_id else None
    except ValueError:
        incident_uuid = None
    async with get_session_factory()() as session:
        if incident_uuid is not None and await session.get(Incident, incident_uuid) is None:
            incident_uuid = None
        session.add(AgentExecution(
            incident_id=incident_uuid, agent_name=record["agent_name"],
            status=ExecutionStatus.COMPLETED if record["status"] == "completed" else ExecutionStatus.FAILED,
            attempt=record["attempt"], started_at=record["started_at"], finished_at=record["finished_at"],
            duration_ms=record["duration_ms"], confidence=record.get("confidence"),
            summary=record.get("summary", ""), input_data=_trim(record.get("input_data", {})),
            output_data=_trim(record.get("output_data", {})), error=record.get("error"),
        ))
        await session.commit()


def _trim(data: dict[str, Any], limit: int = 200_000) -> dict[str, Any]:
    import json

    text = json.dumps(data, default=str)
    return data if len(text) <= limit else {"truncated": True, "preview": text[:5000]}


async def write_audit(entry: dict[str, Any], actor_type: ActorType = ActorType.AGENT, actor_id: str = "remediation",
                      action: str = "remediation.execute") -> None:
    incident_id = entry.get("incident_id")
    async with get_session_factory()() as session:
        session.add(AuditLog(
            actor_type=actor_type, actor_id=str(entry.get("approved_by") or actor_id), action=action,
            target=f"{entry.get('action_id', '')}:{entry.get('target', '')}",
            incident_id=_uuid(incident_id) if incident_id else None,
            params={k: v for k, v in entry.items() if k not in {"incident_id"}},
            outcome=str(entry.get("outcome", "")), detail=str(entry.get("detail", ""))[:1000], ts=utcnow(),
        ))
        await session.commit()


async def timeline_for(incident_id: str) -> list[tuple[datetime, str | None, str, str]]:
    async with get_session_factory()() as session:
        rows = (await session.scalars(select(IncidentEvent).where(
            IncidentEvent.incident_id == _uuid(incident_id)).order_by(IncidentEvent.seq))).all()
        return [(r.ts, r.agent, r.event_type, r.summary) for r in rows]
