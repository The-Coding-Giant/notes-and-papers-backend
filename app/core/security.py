"""Supabase JWT verification.

Chosen per token by its algorithm: HS256 -> SUPABASE_JWT_SECRET (also signs the local DEV_AUTH tokens);
RS256/ES256 -> the project's JWKS endpoint under SUPABASE_URL.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from functools import lru_cache

import jwt
from jwt import PyJWKClient

from app.core.config import get_settings


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class TokenUser:
    id: uuid.UUID
    email: str | None
    display_name: str | None


@lru_cache
def _jwks_client(url: str) -> PyJWKClient:
    return PyJWKClient(f"{url.rstrip('/')}/auth/v1/.well-known/jwks.json", cache_keys=True, lifespan=3600)


def _decode(token: str) -> dict:
    """Choose the verifier from the token's own algorithm, so local dev tokens (HS256, our secret) and real
    Supabase tokens (HS256 with the project secret, or ES256/RS256 through JWKS) can both be accepted."""
    s = get_settings()
    try:
        alg = jwt.get_unverified_header(token).get("alg", "")
        if alg == "HS256":
            if not s.supabase_jwt_secret:
                raise AuthError("HS256 tokens are not accepted: no JWT secret configured")
            return jwt.decode(
                token, s.supabase_jwt_secret, algorithms=["HS256"], audience="authenticated",
                options={"require": ["exp", "sub"]},
            )
        if alg in ("RS256", "ES256") and s.supabase_url:
            key = _jwks_client(s.supabase_url).get_signing_key_from_jwt(token).key
            return jwt.decode(
                token, key, algorithms=["RS256", "ES256"], audience="authenticated",
                options={"require": ["exp", "sub"]},
            )
    except jwt.PyJWTError as e:
        raise AuthError(str(e)) from e
    raise AuthError("authentication is not configured for this token type")


async def verify_token(token: str) -> TokenUser:
    # PyJWKClient does blocking HTTP on a cache miss, so keep it off the event loop.
    claims = await asyncio.to_thread(_decode, token)
    try:
        uid = uuid.UUID(claims["sub"])
    except (KeyError, ValueError) as e:
        raise AuthError("invalid subject") from e
    meta = claims.get("user_metadata") or {}
    return TokenUser(uid, claims.get("email"), meta.get("display_name") or meta.get("full_name") or meta.get("name"))
