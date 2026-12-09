"""Human-in-the-loop approval decisions.

The decision is written to PostgreSQL (and the audit log) *before* the paused
LangGraph thread is resumed. If the process dies in between, the decision is not
lost, and `WorkflowManager.recover()` plus the stored decision let the engineer
retry the resume.
"""

from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy import select

from backend.database import get_session_factory
from backend.events.event_bus import AgentEvent, get_event_bus
from backend.models import ApprovalRequest, AuditLog, RemediationAction, User
from backend.models.enums import ActionStatus, ActorType, ApprovalStatus, UserRole
from backend.orchestration.workflow_manager import get_workflow_manager
from backend.security.action_policy import role_can_approve
from backend.utils.exceptions import ConflictError, NotFoundError, PermissionDeniedError
from backend.utils.helpers import utcnow


async def decide(approval_id: str | uuid.UUID, user: User, decision: Literal["approved", "rejected"],
                 comment: str | None = None) -> ApprovalRequest:
    async with get_session_factory()() as session:
        request = await session.get(ApprovalRequest, uuid.UUID(str(approval_id)))
        if request is None:
            raise NotFoundError("Approval request not found")
        if request.status != ApprovalStatus.PENDING:
            raise ConflictError(f"Approval request is already {request.status.value}")
        required = UserRole(request.required_role)
        if not role_can_approve(user.role, required):
            raise PermissionDeniedError(f"This action needs the '{required.value}' role; you are '{user.role.value}'")

        request.status = ApprovalStatus.APPROVED if decision == "approved" else ApprovalStatus.REJECTED
        request.decided_by_id = user.id
        request.decided_at = utcnow()
        request.comment = (comment or "")[:2000] or None
        action = await session.get(RemediationAction, request.action_ref)
        if action is not None:
            action.status = ActionStatus.APPROVED if decision == "approved" else ActionStatus.REJECTED
        session.add(AuditLog(
            actor_type=ActorType.USER, actor_id=user.email, action=f"approval.{decision}",
            target=f"{action.action_id if action else 'action'}:{action.target_service if action else ''}",
            incident_id=request.incident_id, params={"approval_id": str(request.id), "comment": comment},
            outcome=decision, detail=f"{user.email} {decision} the request", ts=utcnow()))
        await session.commit()
        thread_id = request.graph_thread_id
        incident_id = str(request.incident_id)

    await get_event_bus().publish(AgentEvent(
        incident_id=incident_id, event_type=f"approval_{decision}", agent="human", status=decision,
        summary=f"{user.email} {decision} {action.action_id if action else 'the action'}"
                + (f": {comment}" if comment else "")))
    await get_workflow_manager().resume(thread_id, {"decision": decision, "user": user.email, "comment": comment})
    return request


async def pending_for_incident(incident_id: str) -> ApprovalRequest | None:
    async with get_session_factory()() as session:
        return await session.scalar(select(ApprovalRequest).where(
            ApprovalRequest.incident_id == uuid.UUID(incident_id), ApprovalRequest.status == ApprovalStatus.PENDING))
