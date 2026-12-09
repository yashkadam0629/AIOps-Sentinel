"""Approval Center endpoints."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend import approval_manager
from backend.api.incidents import _approval_dict
from backend.dependencies import SessionDep
from backend.models import ApprovalRequest, EvidenceItem, Incident
from backend.models.enums import ApprovalStatus
from backend.schemas.incident_schema import DecisionRequest
from backend.security.permissions import Operator, Viewer

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


@router.get("")
async def list_approvals(session: SessionDep, _: Viewer, status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
    stmt = (select(ApprovalRequest).options(selectinload(ApprovalRequest.action),
                                            selectinload(ApprovalRequest.decided_by))
            .order_by(ApprovalRequest.requested_at.desc()).limit(min(limit, 200)))
    if status != "all":
        stmt = stmt.where(ApprovalRequest.status == ApprovalStatus(status))
    rows = (await session.scalars(stmt)).all()
    out = []
    for a in rows:
        incident = await session.get(Incident, a.incident_id)
        evidence = (await session.scalars(select(EvidenceItem).where(
            EvidenceItem.incident_id == a.incident_id, EvidenceItem.evidence_key.in_(a.evidence_keys or [])))).all()
        out.append({**_approval_dict(a),
                    "incident": {"id": str(a.incident_id), "code": incident.code if incident else None,
                                 "title": incident.title if incident else None,
                                 "severity": incident.severity.value if incident else None,
                                 "root_cause": incident.root_cause_summary if incident else None,
                                 "confidence": incident.confidence if incident else None},
                    "evidence": [{"key": e.evidence_key, "kind": e.kind.value, "content": e.content} for e in evidence]})
    return out


@router.post("/{approval_id}/approve")
async def approve(approval_id: uuid.UUID, body: DecisionRequest, user: Operator) -> dict[str, Any]:
    request = await approval_manager.decide(approval_id, user, "approved", body.comment)
    return {"approval_id": str(request.id), "status": "approved"}


@router.post("/{approval_id}/reject")
async def reject(approval_id: uuid.UUID, body: DecisionRequest, user: Operator) -> dict[str, Any]:
    request = await approval_manager.decide(approval_id, user, "rejected", body.comment)
    return {"approval_id": str(request.id), "status": "rejected"}
