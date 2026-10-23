"""Local development login. Mounted only when DEV_AUTH=true, ENVIRONMENT != production and a JWT secret is set.

It lets the site be used end to end without a Supabase project: it mints the same kind of HS256 token that
Supabase would, so every other endpoint verifies it through the normal code path.
"""

from __future__ import annotations

import time
import uuid
from typing import Literal

import jwt
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.models import Profile, UserRole
from app.db.session import get_session
from app.devtools import make_pdf

router = APIRouter()


class DevLoginIn(BaseModel):
    email: EmailStr
    role: Literal["user", "moderator", "admin"] = "user"
    display_name: str | None = None


class DevLoginOut(BaseModel):
    access_token: str
    user_id: uuid.UUID
    role: str


@router.post("/dev/login", response_model=DevLoginOut)
async def dev_login(body: DevLoginIn, session: AsyncSession = Depends(get_session)):
    s = get_settings()
    if not s.dev_auth_enabled:
        raise ApiError(404, "Not found")
    uid = uuid.uuid5(uuid.NAMESPACE_DNS, str(body.email).lower())  # same email = same user across logins
    name = body.display_name or str(body.email).split("@")[0]
    stmt = insert(Profile).values(id=uid, display_name=name, role=UserRole(body.role))
    await session.execute(
        stmt.on_conflict_do_update(index_elements=["id"], set_={"role": stmt.excluded.role, "display_name": stmt.excluded.display_name})
    )
    await session.commit()
    now = int(time.time())
    token = jwt.encode(
        {"sub": str(uid), "email": str(body.email), "aud": "authenticated", "iat": now, "exp": now + 7 * 86400,
         "user_metadata": {"display_name": name}},
        s.supabase_jwt_secret, algorithm="HS256",
    )
    return DevLoginOut(access_token=token, user_id=uid, role=body.role)


@router.get("/dev/sample.pdf")
async def sample_pdf(title: str = Query(default="Sample paper", max_length=200)):
    """Stand-in for an original source's PDF, so link-only downloads can be tried locally. Dev only."""
    if not get_settings().dev_auth_enabled:
        raise ApiError(404, "Not found")
    body = make_pdf(title, "Sample PDF served by the local development API.", "In production this link points at the original source.")
    return Response(body, media_type="application/pdf", headers={"Content-Disposition": "inline"})


class PendingPaperIn(BaseModel):
    title: str = "Unclassified demo paper"


@router.post("/dev/pending-paper", status_code=201)
async def pending_paper(body: PendingPaperIn, session: AsyncSession = Depends(get_session)):
    """Create an unclassified, low-confidence paper so the admin review queue can be tried (or tested) locally."""
    if not get_settings().dev_auth_enabled:
        raise ApiError(404, "Not found")
    from app.core.text import slugify
    from app.db.models import Paper, PaperStatus, RightsStatus

    token = uuid.uuid4().hex[:8]
    paper = Paper(
        source_url=f"demo:pending-{token}", title=body.title.strip()[:200] or "Unclassified demo paper",
        slug=f"{slugify(body.title)[:60] or 'demo'}-{token}", kind="question_paper", confidence=0.25,
        rights_status=RightsStatus.link_only, status=PaperStatus.pending_review,
        original_pdf_url=f"http://localhost:8000/api/v1/dev/sample.pdf?title={body.title}",
    )
    session.add(paper)
    await session.commit()
    return {"id": str(paper.id), "slug": paper.slug, "title": paper.title}
