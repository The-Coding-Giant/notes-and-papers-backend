"""Machine-to-machine endpoints, protected by INTERNAL_API_TOKEN only (docs/projectflow.md section 12)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.deps import require_internal_token
from app.services.revalidate import indexnow, revalidate

router = APIRouter(dependencies=[Depends(require_internal_token)])


class RevalidateIn(BaseModel):
    tags: list[str] = Field(default_factory=list, max_length=500)
    paths: list[str] = Field(default_factory=list, max_length=500)


class IndexNowIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=10_000)


@router.post("/revalidate")
async def internal_revalidate(body: RevalidateIn):
    return {"ok": await revalidate(body.tags, body.paths)}


@router.post("/indexnow")
async def internal_indexnow(body: IndexNowIn):
    return {"ok": await indexnow(body.paths)}
