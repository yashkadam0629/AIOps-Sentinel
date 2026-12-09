"""Login and current-user endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import select

from backend.dependencies import SessionDep
from backend.main_limiter import limiter
from backend.models import AuditLog, User
from backend.models.enums import ActorType
from backend.security.authentication import create_access_token, verify_password
from backend.security.permissions import CurrentUser
from backend.utils.exceptions import AuthenticationError
from backend.utils.helpers import utcnow

router = APIRouter(prefix="/api/auth", tags=["auth"])


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    email: str
    full_name: str


class Me(BaseModel):
    id: str
    email: str
    full_name: str
    role: str


@router.post("/login", response_model=TokenResponse)
@limiter.limit("5/minute")
async def login(request: Request, form: Annotated[OAuth2PasswordRequestForm, Depends()],
                session: SessionDep) -> TokenResponse:
    user = await session.scalar(select(User).where(User.email == form.username.strip().lower()))
    if user is None or not user.is_active or not verify_password(form.password, user.password_hash):
        session.add(AuditLog(actor_type=ActorType.USER, actor_id=form.username[:120], action="auth.login",
                             target="auth", params={}, outcome="denied", detail="invalid credentials", ts=utcnow()))
        await session.commit()
        raise AuthenticationError("Incorrect email or password")
    user.last_login_at = utcnow()
    await session.commit()
    return TokenResponse(access_token=create_access_token(str(user.id), user.role.value), role=user.role.value,
                         email=user.email, full_name=user.full_name)


@router.get("/me", response_model=Me)
async def me(user: CurrentUser) -> Me:
    return Me(id=str(user.id), email=user.email, full_name=user.full_name, role=user.role.value)
