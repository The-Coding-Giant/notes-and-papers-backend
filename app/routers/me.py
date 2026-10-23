"""Authenticated user endpoints: profile, bookmarks, download history, uploads (docs/projectflow.md sections 12, 15)."""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import CurrentUser, get_current_user
from app.core.errors import ApiError
from app.core.ratelimit import rate_limit
from app.core.text import slugify
from app.db.models import (
    Bookmark,
    Download,
    File,
    Note,
    Paper,
    PaperStatus,
    Profile,
    RightsStatus,
    Source,
    Subject,
    Term,
)
from app.db.session import get_session
from app.pipeline import extract as extract_mod
from app.schemas import me as M
from app.schemas.public import Paginated, PaperSummary
from app.services.queries import SUMMARY_COLUMNS, published_papers, to_summary
from app.services.storage import LocalStorage, get_storage, paper_key, sha256_hex

router = APIRouter()


def _require_storage() -> None:
    """Uploads need somewhere to keep the file. In link-only mode (STORE_FILES=false) there is none."""
    if not get_settings().store_files:
        raise ApiError(503, "Uploads are paused: this site currently links to original sources instead of storing files.")


MAX_UPLOAD_BYTES = 25 * 1024 * 1024


@router.get("/me", response_model=M.MeOut)
async def me(user: CurrentUser = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    return await _me_out(session, user)


async def _me_out(session: AsyncSession, user: CurrentUser) -> M.MeOut:
    p = await session.get(Profile, user.id)
    return M.MeOut(
        id=user.id, email=user.email, display_name=user.display_name, role=user.role.value,
        avatar=p.avatar if p else None, phone=p.phone if p else None, college=p.college if p else None,
        state=p.state if p else None, city=p.city if p else None, course=p.course if p else None,
    )


@router.patch("/me", response_model=M.MeOut)
async def update_me(body: M.ProfileIn, user: CurrentUser = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    p = await session.get(Profile, user.id)
    if p is None:
        raise ApiError(404, "Profile not found")
    for field, value in body.model_dump(exclude_unset=True).items():
        value = value.strip() if isinstance(value, str) else value
        if field == "display_name":
            if not value:
                raise ApiError(422, "Name cannot be empty")
            p.display_name = value
        else:
            setattr(p, field, value or None)
    await session.commit()
    user.display_name = p.display_name
    return await _me_out(session, user)


# ---------------------------------------------------------------------------------------- bookmarks

@router.get("/me/bookmarks", response_model=Paginated[PaperSummary])
async def list_bookmarks(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    q = published_papers().join(Bookmark, Bookmark.paper_id == Paper.id).where(Bookmark.user_id == user.id)
    total = (await session.execute(select(func.count()).select_from(q.order_by(None).subquery()))).scalar_one()
    rows = (
        await session.execute(q.order_by(Bookmark.created_at.desc()).limit(size).offset((page - 1) * size))
    ).all()
    return Paginated[PaperSummary](items=[to_summary(r) for r in rows], total=total, page=page, size=size)


@router.post("/me/bookmarks", status_code=201)
async def add_bookmark(
    body: M.BookmarkIn, user: CurrentUser = Depends(get_current_user), session: AsyncSession = Depends(get_session)
):
    paper_id = (
        await session.execute(select(Paper.id).where(Paper.slug == body.paper_slug, Paper.status == PaperStatus.published))
    ).scalar_one_or_none()
    if paper_id is None:
        raise ApiError(404, "Paper not found")
    # idempotent: bookmarking twice is not an error
    await session.execute(
        insert(Bookmark).values(user_id=user.id, paper_id=paper_id).on_conflict_do_nothing(index_elements=["user_id", "paper_id"])
    )
    await session.commit()
    return {"paper_slug": body.paper_slug, "bookmarked": True}


@router.delete("/me/bookmarks/{slug}", status_code=204)
async def remove_bookmark(
    slug: str, user: CurrentUser = Depends(get_current_user), session: AsyncSession = Depends(get_session)
):
    paper_id = (await session.execute(select(Paper.id).where(Paper.slug == slug))).scalar_one_or_none()
    if paper_id is not None:
        await session.execute(delete(Bookmark).where(Bookmark.user_id == user.id, Bookmark.paper_id == paper_id))
        await session.commit()
    return Response(status_code=204)


@router.get("/me/downloads", response_model=Paginated[M.DownloadItem])
async def list_downloads(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    base = published_papers(Download.created_at.label("downloaded_at"), *SUMMARY_COLUMNS).join(
        Download, Download.paper_id == Paper.id
    ).where(Download.user_id == user.id)
    total = (await session.execute(select(func.count()).select_from(base.order_by(None).subquery()))).scalar_one()
    rows = (
        await session.execute(base.order_by(Download.created_at.desc()).limit(size).offset((page - 1) * size))
    ).all()
    items = [M.DownloadItem(paper=to_summary(r), downloaded_at=r._mapping["downloaded_at"]) for r in rows]
    return Paginated[M.DownloadItem](items=items, total=total, page=page, size=size)


# ---------------------------------------------------------------------------------------- uploads

def _own_key(user: CurrentUser, key: str) -> str:
    if not key.startswith(f"uploads/{user.id}/") or ".." in key:
        raise ApiError(403, "That upload does not belong to you")
    return key


@router.post("/uploads/presign", response_model=M.PresignOut, dependencies=[Depends(rate_limit("upload", 20, 3600))])
async def presign_upload(body: M.PresignIn, request: Request, user: CurrentUser = Depends(get_current_user)):
    _require_storage()
    if body.content_type != "application/pdf":
        raise ApiError(400, "Only PDF files can be uploaded")
    if body.size_bytes > MAX_UPLOAD_BYTES:
        raise ApiError(413, "Files can be at most 25 MB")
    key = f"uploads/{user.id}/{uuid.uuid4().hex}.pdf"
    storage = get_storage()
    url = await asyncio.to_thread(storage.presigned_put, key, "application/pdf")
    headers = {"Content-Type": "application/pdf"}
    if url is None:  # local dev storage: the API itself accepts the bytes
        url = str(request.base_url).rstrip("/") + f"/api/v1/uploads/local?key={key}"
    return M.PresignOut(key=key, upload_url=url, headers=headers, max_bytes=MAX_UPLOAD_BYTES)


@router.put("/uploads/local", status_code=204)
async def local_upload(request: Request, key: str, user: CurrentUser = Depends(get_current_user)):
    _require_storage()
    storage = get_storage()
    if not isinstance(storage, LocalStorage):
        raise ApiError(404, "Not found")
    _own_key(user, key)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_UPLOAD_BYTES:
            raise ApiError(413, "Files can be at most 25 MB")
    await asyncio.to_thread(storage.put, key, bytes(body), "application/pdf")
    return Response(status_code=204)


@router.post("/uploads/complete", response_model=M.UploadCompleteOut, status_code=201)
async def complete_upload(
    body: M.UploadCompleteIn, user: CurrentUser = Depends(get_current_user), session: AsyncSession = Depends(get_session)
):
    _require_storage()
    key = _own_key(user, body.key)
    storage = get_storage()
    size = await asyncio.to_thread(storage.head, key)
    if size is None:
        raise ApiError(400, "Upload not found. Upload the file first.")
    if size > MAX_UPLOAD_BYTES:
        raise ApiError(413, "Files can be at most 25 MB")
    data = await asyncio.to_thread(storage.get, key)
    if not data.startswith(b"%PDF"):
        raise ApiError(400, "That file is not a valid PDF")

    sha = sha256_hex(data)
    file = (await session.execute(select(File).where(File.sha256 == sha))).scalar_one_or_none()
    duplicate = file is not None
    ex = await asyncio.to_thread(extract_mod.extract, data, allow_ocr=False)
    if file is None:
        canonical = paper_key(sha)
        await asyncio.to_thread(storage.put, canonical, data, "application/pdf")
        file = File(sha256=sha, r2_key=canonical, size_bytes=len(data), pages=ex.pages or None, text_extracted=bool(ex.text))
        session.add(file)
        await session.flush()

    subject = term = None
    if body.subject_id:
        subject = await session.get(Subject, body.subject_id)
        if subject is None:
            raise ApiError(400, "Unknown subject")
        term = await session.get(Term, subject.term_id)
    elif body.term_id:
        term = await session.get(Term, body.term_id)
        if term is None:
            raise ApiError(400, "Unknown term")
        if body.subject_name and body.subject_name.strip():
            name = " ".join(body.subject_name.split())
            slug = slugify(name)
            subject = (
                await session.execute(select(Subject).where(Subject.term_id == term.id, Subject.slug == slug))
            ).scalar_one_or_none()
            if subject is None:  # not public until a moderator publishes a paper in it
                subject = Subject(term_id=term.id, name=name, slug=slug)
                session.add(subject)
                await session.flush()

    token = uuid.uuid4().hex[:10]
    if body.kind == "notes":
        note = Note(
            subject_id=subject.id if subject else None, title=body.title.strip(), slug=f"note-{token}",
            file_id=file.id, author_id=user.id, status=PaperStatus.pending_review,
            description=(body.description or "").strip() or None,
        )
        session.add(note)
        await session.commit()
        return M.UploadCompleteOut(
            paper_id=note.id, kind="note", status=note.status.value, duplicate_of_existing_file=duplicate
        )

    source = (await session.execute(select(Source).where(Source.adapter == "uploads"))).scalars().first()
    paper = Paper(
        source_id=source.id if source else None, source_url=f"upload:{token}", title=body.title.strip(),
        slug=f"upload-{token}", kind=body.kind, year=body.year, file_id=file.id,
        subject_id=subject.id if subject else None, term_id=term.id if term else None,
        course_id=term.course_id if term else None, rights_status=RightsStatus.unknown,
        status=PaperStatus.pending_review, content_text=ex.text or None, confidence=0,
    )
    session.add(paper)
    await session.commit()
    return M.UploadCompleteOut(paper_id=paper.id, status=paper.status.value, duplicate_of_existing_file=duplicate)
