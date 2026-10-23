from __future__ import annotations

import secrets
from dataclasses import dataclass

from fastapi import Depends, Header, Request
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.security import AuthError, TokenUser, verify_token
from app.db.models import Profile, UserRole
from app.db.session import get_session


@dataclass
class CurrentUser:
    id: object
    email: str | None
    role: UserRole
    display_name: str | None

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.admin

    @property
    def is_staff(self) -> bool:
        return self.role in (UserRole.admin, UserRole.moderator)


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


async def _load_profile(session: AsyncSession, tu: TokenUser) -> Profile:
    # First request after sign-up creates the profile row (id = supabase auth.users.id).
    await session.execute(
        insert(Profile).values(id=tu.id, display_name=tu.display_name).on_conflict_do_nothing(index_elements=["id"])
    )
    profile = await session.get(Profile, tu.id)
    await session.commit()
    assert profile is not None
    return profile


async def get_current_user(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    token = _bearer(authorization)
    if not token:
        raise ApiError(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})
    try:
        tu = await verify_token(token)
    except AuthError:
        raise ApiError(401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"}) from None
    profile = await _load_profile(session, tu)
    if profile.is_banned:
        raise ApiError(403, "This account has been suspended")
    return CurrentUser(profile.id, tu.email, profile.role, profile.display_name)


async def get_optional_user(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser | None:
    if not _bearer(authorization):
        return None
    try:
        return await get_current_user(authorization, session)
    except ApiError:
        return None


def require_roles(*roles: UserRole):
    async def dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if user.role not in roles:
            raise ApiError(403, "You do not have permission to do that")
        return user

    return dep


require_admin = require_roles(UserRole.admin)
require_staff = require_roles(UserRole.admin, UserRole.moderator)


async def require_internal_token(request: Request, x_internal_token: str | None = Header(default=None)) -> None:
    expected = get_settings().internal_api_token
    if not expected or not x_internal_token or not secrets.compare_digest(x_internal_token, expected):
        raise ApiError(401, "Invalid internal token")
