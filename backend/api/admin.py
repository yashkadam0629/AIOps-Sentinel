"""Administration: users, policy view, audit log. Every change is audited."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.config import RULES_DIR, get_settings
from backend.dependencies import SessionDep
from backend.models import AuditLog, User
from backend.models.enums import ActorType, UserRole
from backend.remediation.registry import all_actions
from backend.security.authentication import hash_password
from backend.security.permissions import Admin, Approver
from backend.utils.exceptions import ConflictError, NotFoundError, ValidationFailedError
from backend.utils.helpers import utcnow

router = APIRouter(prefix="/api/admin", tags=["admin"])


class NewUser(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=255)
    full_name: str = Field(max_length=120)
    role: UserRole
    password: str = Field(min_length=8, max_length=72)


class UserUpdate(BaseModel):
    role: UserRole | None = None
    is_active: bool | None = None


def _user(u: User) -> dict[str, Any]:
    return {"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": u.role.value,
            "is_active": u.is_active, "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


@router.get("/users")
async def users(session: SessionDep, _: Admin) -> list[dict[str, Any]]:
    return [_user(u) for u in (await session.scalars(select(User).order_by(User.email))).all()]


@router.post("/users", status_code=201)
async def create_user(body: NewUser, session: SessionDep, admin: Admin) -> dict[str, Any]:
    email = body.email.lower()
    if await session.scalar(select(User.id).where(User.email == email)):
        raise ConflictError("A user with this email already exists")
    user = User(email=email, full_name=body.full_name, role=body.role, password_hash=hash_password(body.password))
    session.add(user)
    session.add(AuditLog(actor_type=ActorType.USER, actor_id=admin.email, action="user.create", target=f"user:{email}",
                         params={"role": body.role.value}, outcome="created", detail="", ts=utcnow()))
    await session.commit()
    return _user(user)


@router.patch("/users/{user_id}")
async def update_user(user_id: uuid.UUID, body: UserUpdate, session: SessionDep, admin: Admin) -> dict[str, Any]:
    user = await session.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    if user.id == admin.id and (body.role not in (None, UserRole.ADMIN) or body.is_active is False):
        raise ValidationFailedError("You cannot demote or disable your own account")
    if body.role is not None:
        user.role = body.role
    if body.is_active is not None:
        user.is_active = body.is_active
    session.add(AuditLog(actor_type=ActorType.USER, actor_id=admin.email, action="user.update",
                         target=f"user:{user.email}", params=body.model_dump(mode="json", exclude_none=True),
                         outcome="updated", detail="", ts=utcnow()))
    await session.commit()
    return _user(user)


@router.get("/policy")
async def policy(_: Approver) -> dict[str, Any]:
    """Read-only view: the policy file is changed on disk and reviewed like code, not edited by agents or the UI."""
    return {
        "auto_remediate_low_risk": get_settings().auto_remediate_low_risk,
        "policy_yaml": (RULES_DIR / "action_policy.yaml").read_text(encoding="utf-8"),
        "hard_rules": [
            "Read-only diagnostics run automatically.",
            "High-risk actions always require an approver; no setting can change this.",
            "Low-risk actions on tier-1 services during P1 incidents require approval.",
            "Only actions in the registry can run; LLM output can never become a command.",
        ],
        "actions": [{"id": a.id, "tier": a.tier.value, "description": a.description, "risks": list(a.risks),
                     "timeout_seconds": a.timeout_seconds, "max_retries": a.max_retries} for a in all_actions()],
    }


@router.get("/audit")
async def audit(session: SessionDep, _: Approver, limit: int = Query(100, ge=1, le=1000),
                action: str | None = None) -> list[dict[str, Any]]:
    stmt = select(AuditLog).order_by(AuditLog.ts.desc()).limit(limit)
    if action:
        stmt = stmt.where(AuditLog.action.ilike(f"{action}%"))
    return [{"ts": a.ts.isoformat(), "actor_type": a.actor_type.value, "actor": a.actor_id, "action": a.action,
             "target": a.target, "incident_id": str(a.incident_id) if a.incident_id else None,
             "outcome": a.outcome, "detail": a.detail, "params": a.params} for a in (await session.scalars(stmt)).all()]
