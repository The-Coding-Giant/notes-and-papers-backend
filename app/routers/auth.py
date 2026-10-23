"""Own JWT authentication: email + password, short-lived access token, rotating refresh token.

The access token is an HS256 JWT signed with the shared secret (same claims the rest of the API verifies);
refresh tokens are random, stored only as a SHA-256 hash, and rotated on every use.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.ratelimit import rate_limit
from app.db.models import Profile, RefreshToken, UserRole
from app.db.session import get_session

router = APIRouter()
ACCESS_MINUTES = 60
REFRESH_DAYS = 30


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, salt, digest = stored.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(got.hex(), digest)


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str | None = Field(default=None, max_length=80)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)


class RefreshIn(BaseModel):
    refresh_token: str


class AuthUser(BaseModel):
    id: uuid.UUID
    email: str | None
    display_name: str | None
    role: str


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int
    user: AuthUser


def _access_token(p: Profile) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": str(p.id), "email": p.email, "aud": "authenticated", "iat": now, "exp": now + ACCESS_MINUTES * 60,
         "user_metadata": {"display_name": p.display_name}},
        get_settings().supabase_jwt_secret, algorithm="HS256",
    )


async def _issue(session: AsyncSession, p: Profile) -> TokenOut:
    if not get_settings().supabase_jwt_secret:
        raise ApiError(503, "Authentication is not configured (JWT secret missing)")
    raw = secrets.token_urlsafe(48)
    session.add(RefreshToken(user_id=p.id, token_hash=_sha(raw), expires_at=datetime.now(UTC) + timedelta(days=REFRESH_DAYS)))
    await session.commit()
    return TokenOut(
        access_token=_access_token(p), refresh_token=raw, expires_in=ACCESS_MINUTES * 60,
        user=AuthUser(id=p.id, email=p.email, display_name=p.display_name, role=p.role.value),
    )


async def _by_email(session: AsyncSession, email: str) -> Profile | None:
    return (await session.execute(select(Profile).where(func.lower(Profile.email) == email.lower()))).scalar_one_or_none()


@router.post("/auth/register", response_model=TokenOut, status_code=201, dependencies=[Depends(rate_limit("register", 10, 3600))])
async def register(body: RegisterIn, session: AsyncSession = Depends(get_session)):
    if await _by_email(session, body.email):
        raise ApiError(409, "An account with this email already exists")
    p = Profile(
        id=uuid.uuid4(), email=str(body.email).lower(), password_hash=hash_password(body.password),
        display_name=body.display_name or str(body.email).split("@")[0], role=UserRole.user,
    )
    session.add(p)
    await session.flush()
    return await _issue(session, p)


@router.post("/auth/login", response_model=TokenOut, dependencies=[Depends(rate_limit("login", 10, 60))])
async def login(body: LoginIn, session: AsyncSession = Depends(get_session)):
    p = await _by_email(session, body.email)
    ok = verify_password(body.password, p.password_hash if p else None)
    if not p or not ok:
        raise ApiError(401, "Incorrect email or password")
    if p.is_banned:
        raise ApiError(403, "This account has been suspended")
    return await _issue(session, p)


@router.post("/auth/refresh", response_model=TokenOut, dependencies=[Depends(rate_limit("refresh", 60, 60))])
async def refresh(body: RefreshIn, session: AsyncSession = Depends(get_session)):
    row = (await session.execute(select(RefreshToken).where(RefreshToken.token_hash == _sha(body.refresh_token)))).scalar_one_or_none()
    now = datetime.now(UTC)
    if row is None or row.revoked_at is not None or row.expires_at < now:
        raise ApiError(401, "Session expired, please sign in again")
    p = await session.get(Profile, row.user_id)
    if p is None or p.is_banned:
        raise ApiError(401, "Session expired, please sign in again")
    row.revoked_at = now
    return await _issue(session, p)


@router.post("/auth/logout", status_code=204)
async def logout(body: RefreshIn, session: AsyncSession = Depends(get_session)):
    row = (await session.execute(select(RefreshToken).where(RefreshToken.token_hash == _sha(body.refresh_token)))).scalar_one_or_none()
    if row and row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        await session.commit()
