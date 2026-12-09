"""Authentication and role-based access dependencies for the API."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session
from backend.models import User
from backend.models.enums import UserRole
from backend.security.authentication import decode_access_token
from backend.utils.exceptions import AuthenticationError, PermissionDeniedError

oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)

ROLE_RANK = {UserRole.VIEWER: 0, UserRole.OPERATOR: 1, UserRole.APPROVER: 2, UserRole.ADMIN: 3}


async def user_from_token(token: str | None, session: AsyncSession) -> User:
    if not token:
        raise AuthenticationError("Not authenticated")
    claims = decode_access_token(token)
    try:
        user = await session.get(User, uuid.UUID(str(claims["sub"])))
    except ValueError as exc:
        raise AuthenticationError("Malformed token subject") from exc
    if user is None or not user.is_active:
        raise AuthenticationError("User not found or disabled")
    return user


async def current_user(token: Annotated[str | None, Depends(oauth2)],
                       session: Annotated[AsyncSession, Depends(get_session)]) -> User:
    return await user_from_token(token, session)


def require_role(minimum: UserRole) -> Callable[..., Coroutine[Any, Any, User]]:
    async def checker(user: Annotated[User, Depends(current_user)]) -> User:
        if ROLE_RANK[user.role] < ROLE_RANK[minimum]:
            raise PermissionDeniedError(f"Requires the '{minimum.value}' role or higher")
        return user

    return checker


CurrentUser = Annotated[User, Depends(current_user)]
Viewer = Annotated[User, Depends(require_role(UserRole.VIEWER))]
Operator = Annotated[User, Depends(require_role(UserRole.OPERATOR))]
Approver = Annotated[User, Depends(require_role(UserRole.APPROVER))]
Admin = Annotated[User, Depends(require_role(UserRole.ADMIN))]
