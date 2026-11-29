"""Admin / moderator API (docs/projectflow.md sections 12-13).

Moderators: review queue, content moderation, uploads, reports. Admins: everything else.
Every state change writes an audit_log row when AUDIT_LOG_ENABLED is true (off by default).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response, UploadFile
from fastapi import File as FormFile
from sqlalchemy import Select, String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import CurrentUser, require_admin, require_staff
from app.core.errors import ApiError
from app.core.ratelimit import rate_limit
from app.core.text import slugify
from app.db.models import (
    AuditLog,
    Bookmark,
    ChatConversation,
    ChatMessage,
    Course,
    CrawlRun,
    Event,
    File,
    Job,
    Note,
    Paper,
    PaperStatus,
    Profile,
    Report,
    RightsStatus,
    RunStatus,
    SearchLog,
    SeoPage,
    Setting,
    SlugRedirect,
    Source,
    Subject,
    Term,
    UserRole,
)
from app.db.session import get_session
from app.schemas import admin as A
from app.schemas.public import Paginated
from app.services import covers, github, rollup, seo
from app.services.chat import load_conversation_messages
from app.services.filesend import file_response
from app.services.insights import ranked_downloads, ranked_searches
from app.services.revalidate import Impact, publish_impact
from app.services.storage import asigned_url

router = APIRouter()
staff = [Depends(require_staff)]
admin_only = [Depends(require_admin)]

# Sources that may only be enabled after a human confirms written permission (docs/projectflow.md rule 2.1).
PERMISSION_REQUIRED_ADAPTERS = {"uoronline", "rtuonline", "pyqonline"}
SETTING_KEYS = {
    "auto_publish_confidence",
    "alert_recipients",
    "feature_flags",
    "rate_limits",
    "anomaly_drop_ratio",
    "crawl_config",
    "download_access",
}


def _now() -> datetime:
    return datetime.now(UTC)


async def audit(session: AsyncSession, actor: CurrentUser, action: str, entity: str, entity_id: Any, diff: dict | None = None) -> None:
    """Record an admin action. Switched off by default (AUDIT_LOG_ENABLED): the calls stay, nothing is stored."""
    if not get_settings().audit_log_enabled:
        return
    session.add(AuditLog(actor_id=actor.id, action=action, entity=entity, entity_id=str(entity_id), diff=diff))


def _page(page: int, size: int):
    return (page - 1) * size, size


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return str(v) if isinstance(v, (uuid.UUID, datetime)) else v


def _enum_val(v: Any) -> Any:
    return _jsonable(v.value if hasattr(v, "value") else v)


# ---------------------------------------------------------------------------------------- papers

def _paper_select() -> Select:
    return (
        select(Paper, Course.name, Term.slug, Subject.name, Source.name)
        .select_from(Paper)
        .outerjoin(Course, Paper.course_id == Course.id)
        .outerjoin(Term, Paper.term_id == Term.id)
        .outerjoin(Subject, Paper.subject_id == Subject.id)
        .outerjoin(Source, Paper.source_id == Source.id)
    )


def _to_admin_paper(row, *, preview_url: str | None = None, excerpt: bool = False) -> A.AdminPaper:
    p, course_name, term_slug, subject_name, source_name = row
    return A.AdminPaper(
        id=p.id, slug=p.slug, title=p.title,
        status=p.status.value if hasattr(p.status, "value") else str(p.status or "unpublished"),
        confidence=float(p.confidence) if p.confidence is not None else None,
        year=p.year, session=p.session, paper_code=p.paper_code,
        kind=str(p.kind) if p.kind else "question_paper",
        course_id=p.course_id,
        course_name=course_name, term_id=p.term_id, term_slug=term_slug, subject_id=p.subject_id,
        subject_name=subject_name, source_id=p.source_id, source_name=source_name, source_url=p.source_url,
        original_pdf_url=p.original_pdf_url, has_file=p.file_id is not None, preview_url=preview_url,
        rights_status=p.rights_status.value if hasattr(p.rights_status, "value") else str(p.rights_status or "unknown"),
        missing_from_source=bool(p.missing_from_source),
        download_count=p.download_count or 0, meta_title=p.meta_title, meta_description=p.meta_description,
        content_excerpt=(p.content_text or "")[:1500] if excerpt else None,
        created_at=p.created_at, updated_at=p.updated_at, published_at=p.published_at,
    )


async def _impact(session: AsyncSession, paper: Paper) -> Impact:
    impact = Impact()
    course = await session.get(Course, paper.course_id) if paper.course_id else None
    term = await session.get(Term, paper.term_id) if paper.term_id else None
    subject = await session.get(Subject, paper.subject_id) if paper.subject_id else None
    impact.add_paper(paper.slug, course.slug if course else None, term.slug if term else None, subject.slug if subject else None)
    return impact


async def _get_paper(session: AsyncSession, paper_id: uuid.UUID) -> Paper:
    p = await session.get(Paper, paper_id)
    if p is None:
        raise ApiError(404, "Paper not found")
    return p


async def _preview(paper: Paper, session: AsyncSession) -> str | None:
    if not paper.file_id:
        return None
    f = await session.get(File, paper.file_id)
    return await asigned_url(f.r2_key, 600) if f else None


@router.get("/review-queue", response_model=Paginated[A.AdminPaper], dependencies=staff)
@router.get("/review", response_model=Paginated[A.AdminPaper], dependencies=staff, include_in_schema=False)
async def review_queue(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    source_id: uuid.UUID | None = None,
    max_confidence: float | None = Query(default=None, ge=0, le=1),
    session: AsyncSession = Depends(get_session),
):
    q = _paper_select().where(Paper.status == PaperStatus.pending_review)
    if source_id:
        q = q.where(Paper.source_id == source_id)
    if max_confidence is not None:
        q = q.where(Paper.confidence <= max_confidence)
    total = (await session.execute(select(func.count()).select_from(q.order_by(None).subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(q.order_by(Paper.confidence.desc().nulls_last(), Paper.created_at).limit(lim).offset(off))).all()
    return Paginated[A.AdminPaper](items=[_to_admin_paper(r) for r in rows], total=total, page=page, size=size)


@router.get("/uploads", response_model=Paginated[A.AdminPaper], dependencies=staff)
async def uploads_queue(
    page: int = Query(default=1, ge=1), size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    q = _paper_select().where(Source.adapter == "uploads", Paper.status == PaperStatus.pending_review)
    total = (await session.execute(select(func.count()).select_from(q.order_by(None).subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(q.order_by(Paper.created_at).limit(lim).offset(off))).all()
    return Paginated[A.AdminPaper](items=[_to_admin_paper(r) for r in rows], total=total, page=page, size=size)


@router.get("/papers", response_model=Paginated[A.AdminPaper], dependencies=staff)
async def list_papers(
    q: str | None = Query(default=None, max_length=120),
    status: A.StatusT | None = None,
    course_id: uuid.UUID | None = None,
    missing_from_source: bool | None = None,
    page: int = Query(default=1, ge=1), size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    stmt = _paper_select()
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Paper.title.ilike(like), Paper.slug.ilike(like), Paper.paper_code.ilike(like)))
    if status:
        stmt = stmt.where(Paper.status == status)
    if course_id:
        stmt = stmt.where(Paper.course_id == course_id)
    if missing_from_source is not None:
        stmt = stmt.where(Paper.missing_from_source.is_(missing_from_source))
    total = (await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(stmt.order_by(Paper.updated_at.desc()).limit(lim).offset(off))).all()
    return Paginated[A.AdminPaper](items=[_to_admin_paper(r) for r in rows], total=total, page=page, size=size)


@router.get("/papers/{paper_id}", response_model=A.AdminPaper, dependencies=staff)
async def get_paper(paper_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    row = (await session.execute(_paper_select().where(Paper.id == paper_id))).first()
    if row is None:
        raise ApiError(404, "Paper not found")
    return _to_admin_paper(row, preview_url=await _preview(row[0], session), excerpt=True)


@router.get("/papers/{paper_id}/file", dependencies=staff)
async def paper_file(paper_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    """Preview for reviewers, regardless of publication status."""
    paper = await _get_paper(session, paper_id)
    f = await session.get(File, paper.file_id) if paper.file_id else None
    if f is None:
        raise ApiError(404, "This paper has no stored file")
    return await file_response(f, inline=True)


async def _apply_status(session: AsyncSession, paper: Paper, new: PaperStatus, actor: CurrentUser) -> bool:
    if paper.status == new:
        return False
    if new == PaperStatus.published:
        if not paper.subject_id:
            raise ApiError(400, f"'{paper.title}' needs a course, term and subject before it can be published")
        paper.published_at = paper.published_at or _now()
    old = paper.status
    paper.status = new
    await audit(session, actor, f"paper.{new.value}", "paper", paper.id, {"from": old.value, "to": new.value, "slug": paper.slug})
    return True


@router.patch("/papers/{paper_id}", response_model=A.AdminPaper, dependencies=staff)
async def patch_paper(
    paper_id: uuid.UUID, body: A.PaperPatch, background: BackgroundTasks,
    actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session),
):
    paper = await _get_paper(session, paper_id)
    changes = body.model_dump(exclude_unset=True)
    if "rights_status" in changes and not actor.is_admin:
        raise ApiError(403, "Only admins can change rights status")
    old_slug = paper.slug
    diff: dict[str, Any] = {}

    # keep the hierarchy consistent: subject decides term, term decides course
    if changes.get("subject_id"):
        subject = await session.get(Subject, changes["subject_id"])
        if subject is None:
            raise ApiError(400, "Unknown subject")
        term = await session.get(Term, subject.term_id)
        changes["term_id"], changes["course_id"] = term.id, term.course_id
    elif changes.get("term_id"):
        term = await session.get(Term, changes["term_id"])
        if term is None:
            raise ApiError(400, "Unknown term")
        changes["course_id"] = term.course_id

    if "slug" in changes and changes["slug"] and changes["slug"] != old_slug:
        taken = (await session.execute(select(Paper.id).where(Paper.slug == changes["slug"]))).first()
        if taken:
            raise ApiError(409, "That slug is already used")
        session.add(SlugRedirect(old_slug=old_slug, entity="paper", new_slug=changes["slug"]))
    if changes.get("rights_status"):
        changes["rights_status"] = RightsStatus(changes["rights_status"])
    for k, v in changes.items():
        if getattr(paper, k) != v and (v is not None or k in ("year", "session", "paper_code", "meta_title", "meta_description")):
            diff[k] = {"from": _enum_val(getattr(paper, k)), "to": _enum_val(v)}
            setattr(paper, k, v)
    if diff:
        await audit(session, actor, "paper.update", "paper", paper.id, diff)
    await session.commit()
    if diff and paper.status == PaperStatus.published:
        impact = await _impact(session, paper)
        impact.tags.add(f"paper:{old_slug}")
        background.add_task(publish_impact, impact)
    row = (await session.execute(_paper_select().where(Paper.id == paper_id))).first()
    return _to_admin_paper(row, excerpt=True)


async def _transition(
    session: AsyncSession, paper_id: uuid.UUID, new: PaperStatus, actor: CurrentUser, background: BackgroundTasks
) -> A.AdminPaper:
    paper = await _get_paper(session, paper_id)
    changed = await _apply_status(session, paper, new, actor)
    await session.commit()
    if changed:
        background.add_task(publish_impact, await _impact(session, paper))
    row = (await session.execute(_paper_select().where(Paper.id == paper_id))).first()
    return _to_admin_paper(row)


@router.post("/papers/{paper_id}/publish", response_model=A.AdminPaper)
async def publish_paper(paper_id: uuid.UUID, background: BackgroundTasks, actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    return await _transition(session, paper_id, PaperStatus.published, actor, background)


@router.post("/papers/{paper_id}/unpublish", response_model=A.AdminPaper)
async def unpublish_paper(paper_id: uuid.UUID, background: BackgroundTasks, actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    """One-click takedown (docs/projectflow.md rule 2.1)."""
    return await _transition(session, paper_id, PaperStatus.unpublished, actor, background)


@router.post("/papers/{paper_id}/reject", response_model=A.AdminPaper)
async def reject_paper(paper_id: uuid.UUID, background: BackgroundTasks, actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    return await _transition(session, paper_id, PaperStatus.rejected, actor, background)


@router.post("/papers/bulk")
async def bulk_papers(body: A.BulkAction, background: BackgroundTasks, actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    target = {"publish": PaperStatus.published, "unpublish": PaperStatus.unpublished, "reject": PaperStatus.rejected}[body.action]
    papers = (await session.execute(select(Paper).where(Paper.id.in_(body.ids)))).scalars().all()
    done, skipped = 0, []
    impact = Impact()
    for p in papers:
        try:
            if await _apply_status(session, p, target, actor):
                done += 1
                sub = await _impact(session, p)
                impact.tags |= sub.tags
                impact.paths |= sub.paths
                impact.urls |= sub.urls
        except ApiError as e:
            skipped.append({"id": str(p.id), "reason": e.detail})
    await session.commit()
    if done:
        background.add_task(publish_impact, impact)
    return {"updated": done, "skipped": skipped, "not_found": len(body.ids) - len(papers)}


@router.post("/papers/{paper_id}/merge", response_model=A.AdminPaper)
async def merge_paper(
    paper_id: uuid.UUID, body: A.MergeIn, background: BackgroundTasks,
    actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session),
):
    """Merge a duplicate into another paper: reject it, 301 its slug, move bookmarks. Nothing is deleted."""
    if paper_id == body.into_id:
        raise ApiError(400, "Cannot merge a paper into itself")
    dup = await _get_paper(session, paper_id)
    target = await _get_paper(session, body.into_id)
    dup.status = PaperStatus.rejected
    session.add(SlugRedirect(old_slug=dup.slug, entity="paper", new_slug=target.slug))
    existing = set((await session.execute(select(Bookmark.user_id).where(Bookmark.paper_id == target.id))).scalars())
    for b in (await session.execute(select(Bookmark).where(Bookmark.paper_id == dup.id))).scalars():
        if b.user_id in existing:
            await session.delete(b)
        else:
            b.paper_id = target.id
    await audit(session, actor, "paper.merge", "paper", dup.id, {"into": str(target.id), "slug": dup.slug, "into_slug": target.slug})
    await session.commit()
    imp = await _impact(session, target)
    imp.tags.add(f"paper:{dup.slug}")
    background.add_task(publish_impact, imp)
    row = (await session.execute(_paper_select().where(Paper.id == target.id))).first()
    return _to_admin_paper(row)


# ---------------------------------------------------------------------------------------- notes

@router.get("/notes", dependencies=staff)
async def list_notes(
    status: A.StatusT | None = "pending_review",
    page: int = Query(default=1, ge=1), size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    q = select(Note, Subject.name).outerjoin(Subject, Note.subject_id == Subject.id)
    if status:
        q = q.where(Note.status == status)
    total = (await session.execute(select(func.count()).select_from(q.order_by(None).subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(q.order_by(Note.created_at.desc()).limit(lim).offset(off))).all()
    items = [
        {"id": n.id, "slug": n.slug, "title": n.title, "description": n.description, "status": n.status.value,
         "subject_name": sn, "author_id": n.author_id, "has_file": n.file_id is not None, "created_at": n.created_at}
        for n, sn in rows
    ]
    return {"items": items, "total": total, "page": page, "size": size}


@router.post("/notes/{note_id}/{action}")
async def moderate_note(
    note_id: uuid.UUID, action: Literal["publish", "unpublish", "reject"], background: BackgroundTasks,
    actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session),
):
    note = await session.get(Note, note_id)
    if note is None:
        raise ApiError(404, "Note not found")
    new = {"publish": PaperStatus.published, "unpublish": PaperStatus.unpublished, "reject": PaperStatus.rejected}[action]
    old = note.status
    note.status = new
    await audit(session, actor, f"note.{new.value}", "note", note.id, {"from": old.value, "to": new.value, "slug": note.slug})
    await session.commit()
    impact = Impact()
    impact.paths |= {"/notes", f"/notes/{note.slug}"}
    impact.tags.add("notes")
    background.add_task(publish_impact, impact)
    return {"id": note.id, "status": note.status.value}


@router.get("/notes/{note_id}/file", dependencies=staff)
async def note_file(note_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    note = await session.get(Note, note_id)
    f = await session.get(File, note.file_id) if note and note.file_id else None
    if f is None:
        raise ApiError(404, "This note has no stored file")
    return await file_response(f, inline=True)


# ---------------------------------------------------------------------------------------- reports

@router.get("/reports", response_model=Paginated[A.ReportOut], dependencies=staff)
async def list_reports(
    status: str | None = Query(default="open"),
    q: str | None = Query(default=None, max_length=120),
    email: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1), size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    q_stmt = select(Report, Paper.slug).outerjoin(Paper, Report.paper_id == Paper.id)
    if status and status.lower() not in ("all", "any", "*", ""):
        q_stmt = q_stmt.where(Report.status == status.lower())
    if email and email.strip():
        q_stmt = q_stmt.where(func.lower(Report.email) == email.strip().lower())
    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        q_stmt = q_stmt.where(
            func.lower(Report.details).like(needle)
            | func.lower(Report.email).like(needle)
            | func.lower(Report.reason).like(needle)
        )
    total = (await session.execute(select(func.count()).select_from(q_stmt.order_by(None).subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(q_stmt.order_by(Report.created_at.desc()).limit(lim).offset(off))).all()
    items = [
        A.ReportOut(id=r.id, paper_id=r.paper_id, paper_slug=slug, reason=r.reason, details=r.details, email=r.email,
                    status=r.status, created_at=r.created_at)
        for r, slug in rows
    ]
    return Paginated[A.ReportOut](items=items, total=total, page=page, size=size)


@router.patch("/reports/{report_id}", response_model=A.ReportOut)
async def patch_report(
    report_id: uuid.UUID, body: A.ReportPatch, background: BackgroundTasks,
    actor: CurrentUser = Depends(require_staff), session: AsyncSession = Depends(get_session),
):
    report = await session.get(Report, report_id)
    if report is None:
        raise ApiError(404, "Report not found")
    slug = None
    if body.unpublish_paper and report.paper_id:
        paper = await _get_paper(session, report.paper_id)
        slug = paper.slug
        if await _apply_status(session, paper, PaperStatus.unpublished, actor):
            background.add_task(publish_impact, await _impact(session, paper))
    if body.reply and body.reply.strip():
        reply_text = body.reply.strip()
        report.details = f"{report.details or ''}\n\n[Admin Reply]: {reply_text}"
    report.status = body.status
    await audit(session, actor, "report.update", "report", report.id, {"status": body.status, "unpublished": body.unpublish_paper, "reply": bool(body.reply)})
    await session.commit()
    if slug is None and report.paper_id:
        slug = (await session.execute(select(Paper.slug).where(Paper.id == report.paper_id))).scalar_one_or_none()
    return A.ReportOut(id=report.id, paper_id=report.paper_id, paper_slug=slug, reason=report.reason, details=report.details,
                       email=report.email, status=report.status, created_at=report.created_at)


# ---------------------------------------------------------------------------------------- support chat (1-on-1)

def _chat_summary(c: ChatConversation) -> A.AdminChatSummaryOut:
    return A.AdminChatSummaryOut(
        id=c.id,
        guest_key=c.guest_key,
        guest_name=c.guest_name,
        guest_email=c.guest_email,
        unread_by_admin=c.unread_by_admin or 0,
        last_message_text=c.last_message_text,
        last_message_sender=c.last_message_sender,
        last_message_at=c.last_message_at,
        created_at=c.created_at,
    )


@router.get("/chats", response_model=list[A.AdminChatSummaryOut], dependencies=staff)
async def list_chats(
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=100, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    """List unique user/guest support conversations (one row per user)."""
    stmt = select(ChatConversation)
    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        stmt = stmt.where(
            func.lower(func.coalesce(ChatConversation.guest_name, "")).like(needle)
            | func.lower(func.coalesce(ChatConversation.guest_email, "")).like(needle)
            | func.lower(func.coalesce(ChatConversation.last_message_text, "")).like(needle)
        )
    rows = (
        await session.execute(
            stmt.order_by(ChatConversation.last_message_at.desc()).limit(limit)
        )
    ).scalars().all()
    return [_chat_summary(c) for c in rows]


@router.get("/chats/unread", response_model=A.AdminChatUnreadCountOut, dependencies=staff)
async def chats_unread_count(session: AsyncSession = Depends(get_session)):
    row = (
        await session.execute(
            select(
                func.count(ChatConversation.id),
                func.coalesce(func.sum(ChatConversation.unread_by_admin), 0),
            ).where(ChatConversation.unread_by_admin > 0)
        )
    ).one()
    return A.AdminChatUnreadCountOut(
        unread_conversations=int(row[0] or 0),
        unread_messages=int(row[1] or 0),
    )


@router.get("/chats/{conversation_id}", response_model=A.AdminChatDetailOut, dependencies=staff)
async def get_chat_detail(
    conversation_id: uuid.UUID,
    mark_read: bool = Query(default=True),
    session: AsyncSession = Depends(get_session),
):
    conv = await session.get(ChatConversation, conversation_id, with_for_update=True if mark_read else None)
    if conv is None:
        raise ApiError(404, "Conversation not found")
    msgs = await load_conversation_messages(session, conv.id)
    if mark_read and (conv.unread_by_admin or 0) > 0:
        conv.unread_by_admin = 0
        await session.commit()
    return A.AdminChatDetailOut(
        **_chat_summary(conv).model_dump(),
        messages=[
            A.AdminChatMessageOut(
                id=m.id,
                sender="admin" if m.sender == "admin" else "guest",
                text=m.text,
                created_at=m.created_at,
            )
            for m in msgs
        ],
    )


@router.post("/chats/{conversation_id}/messages", response_model=A.AdminChatMessageOut, status_code=201, dependencies=staff)
async def reply_to_chat(
    conversation_id: uuid.UUID,
    body: A.AdminChatReplyIn,
    session: AsyncSession = Depends(get_session),
    actor: CurrentUser = Depends(require_staff),
):
    conv = await session.get(ChatConversation, conversation_id, with_for_update=True)
    if conv is None:
        raise ApiError(404, "Conversation not found")

    clean_text = body.text.strip()
    now = datetime.now(UTC)
    msg = ChatMessage(
        conversation_id=conv.id,
        sender="admin",
        text=clean_text,
        created_at=now,
    )
    session.add(msg)
    conv.last_message_text = clean_text[:300]
    conv.last_message_sender = "admin"
    conv.last_message_at = now
    conv.unread_by_admin = 0
    conv.unread_by_guest = (conv.unread_by_guest or 0) + 1

    await audit(session, actor, "chat.reply", "chat_conversation", conv.id, {"length": len(clean_text)})
    await session.commit()
    await session.refresh(msg)
    return A.AdminChatMessageOut(id=msg.id, sender="admin", text=msg.text, created_at=msg.created_at)


@router.post("/chats/{conversation_id}/read", status_code=204, dependencies=staff)
async def mark_chat_read(
    conversation_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
):
    conv = await session.get(ChatConversation, conversation_id, with_for_update=True)
    if conv and (conv.unread_by_admin or 0) > 0:
        conv.unread_by_admin = 0
        await session.commit()


@router.delete("/chats/{conversation_id}", status_code=204, dependencies=staff)
async def delete_chat(
    conversation_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CurrentUser = Depends(require_staff),
):
    conv = await session.get(ChatConversation, conversation_id, with_for_update=True)
    if conv is None:
        raise ApiError(404, "Conversation not found")
    await audit(session, actor, "chat.delete", "chat_conversation", conv.id, {"guest_key": conv.guest_key})
    await session.delete(conv)
    await session.commit()


# ---------------------------------------------------------------------------------------- sources & runs

async def _source_out(session: AsyncSession, s: Source) -> A.SourceOut:
    last = (
        await session.execute(select(CrawlRun.status).where(CrawlRun.source_id == s.id).order_by(CrawlRun.created_at.desc()).limit(1))
    ).scalar_one_or_none()
    return A.SourceOut(
        id=s.id, name=s.name, adapter=s.adapter, base_url=s.base_url, enabled=s.enabled, rights_status=s.rights_status.value,
        respect_robots=s.respect_robots, permission_note=s.permission_note, schedule_cron=s.schedule_cron,
        rate_per_sec=float(s.rate_per_sec), config=s.config or {}, last_run_at=s.last_run_at,
        last_run_status=last.value if last else None,
    )


def _check_permission(adapter: str, *, enabling: bool, disabling_robots: bool, confirmed: bool, note: str | None) -> None:
    if (enabling and adapter in PERMISSION_REQUIRED_ADAPTERS) or disabling_robots:
        if not confirmed or not (note and note.strip()):
            raise ApiError(
                400,
                "This needs written permission from the site owner: tick the confirmation and record it in the permission note.",
            )


def _validate_cron(expr: str) -> None:
    from croniter import croniter

    if not croniter.is_valid(expr):
        raise ApiError(422, "Invalid cron expression")


@router.get("/sources", response_model=list[A.SourceOut], dependencies=admin_only)
async def list_sources(session: AsyncSession = Depends(get_session)):
    return [await _source_out(session, s) for s in (await session.execute(select(Source).order_by(Source.name))).scalars()]


@router.post("/sources", response_model=A.SourceOut, status_code=201)
async def create_source(body: A.SourceIn, actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    from app.pipeline.adapters.registry import ADAPTERS

    if body.adapter not in ADAPTERS:
        raise ApiError(422, f"Unknown adapter. Available: {', '.join(sorted(ADAPTERS))}")
    _validate_cron(body.schedule_cron)
    _check_permission(body.adapter, enabling=body.enabled, disabling_robots=not body.respect_robots,
                      confirmed=body.permission_confirmed, note=body.permission_note)
    data = body.model_dump(exclude={"permission_confirmed"})
    data["rights_status"] = RightsStatus(data["rights_status"])
    s = Source(**data)
    session.add(s)
    await session.flush()
    await audit(session, actor, "source.create", "source", s.id, {"name": s.name, "adapter": s.adapter, "enabled": s.enabled})
    await session.commit()
    return await _source_out(session, s)


@router.patch("/sources/{source_id}", response_model=A.SourceOut)
async def patch_source(source_id: uuid.UUID, body: A.SourcePatch, actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    s = await session.get(Source, source_id)
    if s is None:
        raise ApiError(404, "Source not found")
    changes = body.model_dump(exclude_unset=True, exclude={"permission_confirmed"})
    if "schedule_cron" in changes:
        _validate_cron(changes["schedule_cron"])
    note = changes.get("permission_note", s.permission_note)
    _check_permission(
        s.adapter,
        enabling=changes.get("enabled") is True and not s.enabled,
        disabling_robots=changes.get("respect_robots") is False and s.respect_robots,
        confirmed=body.permission_confirmed, note=note,
    )
    diff = {}
    if changes.get("rights_status"):
        changes["rights_status"] = RightsStatus(changes["rights_status"])
    for k, v in changes.items():
        cur = getattr(s, k)
        if cur != v:
            diff[k] = {"from": _enum_val(cur), "to": _enum_val(v)}
            setattr(s, k, v)
    if diff:
        await audit(session, actor, "source.update", "source", s.id, diff)
    await session.commit()
    return await _source_out(session, s)


@router.post("/sources/{source_id}/run", response_model=A.RunNowOut, status_code=202)
async def run_source_now(
    source_id: uuid.UUID, force: bool = False,
    actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session),
):
    """Queue a run and dispatch the GitHub workflow; the pipeline updates this same crawl_runs row."""
    s = await session.get(Source, source_id)
    if s is None:
        raise ApiError(404, "Source not found")
    if not s.enabled:
        raise ApiError(400, "Enable the source before running it")
    running = (
        await session.execute(select(CrawlRun.id).where(CrawlRun.source_id == s.id, CrawlRun.status.in_([RunStatus.queued, RunStatus.running])))
    ).first()
    if running:
        raise ApiError(409, "A run for this source is already queued or running")
    run = CrawlRun(source_id=s.id, status=RunStatus.queued, trigger="manual")
    session.add(run)
    await session.flush()
    job = Job(type="crawl_source", payload={"source_id": str(s.id), "run_id": str(run.id), "force": force}, created_by=actor.id)
    session.add(job)
    await audit(session, actor, "source.run", "source", s.id, {"run_id": str(run.id), "force": force})
    await session.commit()
    try:
        await github.dispatch_crawl(str(s.id), str(run.id), force)
    except (github.DispatchError, httpx.HTTPError) as e:
        run.status, run.error, run.finished_at = RunStatus.failed, f"could not start workflow: {e}", _now()
        job.status, job.last_error = RunStatus.failed, str(e)
        await session.commit()
        raise ApiError(502, f"Could not start the GitHub workflow: {e}") from e
    return A.RunNowOut(run_id=run.id, job_id=job.id, dispatched=True)


@router.post("/sources/{source_id}/test", dependencies=admin_only)
async def test_source(source_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    """Test connection: base URL reachable? robots.txt readable? does it allow us?"""
    from urllib import robotparser
    from urllib.parse import urlsplit

    s = await session.get(Source, source_id)
    if s is None:
        raise ApiError(404, "Source not found")
    ua = get_settings().user_agent
    out: dict[str, Any] = {"url": s.base_url, "reachable": False, "status": None, "robots": None, "allowed_by_robots": None}
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": ua}) as c:
            r = await c.get(s.base_url)
            out.update(reachable=r.status_code < 500, status=r.status_code)
            p = urlsplit(s.base_url)
            rr = await c.get(f"{p.scheme}://{p.netloc}/robots.txt")
            out["robots"] = rr.status_code
            if rr.status_code == 200:
                rp = robotparser.RobotFileParser()
                rp.parse(rr.text.splitlines())
                out["allowed_by_robots"] = rp.can_fetch(ua, s.base_url)
            elif rr.status_code in (401, 403):
                out["allowed_by_robots"] = False
            else:
                out["allowed_by_robots"] = True
    except httpx.HTTPError as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def _run_out(run: CrawlRun, source_name: str | None, detail: bool = False):
    dur = (run.finished_at - run.started_at).total_seconds() if run.finished_at and run.started_at else None
    data = dict(
        id=run.id, source_id=run.source_id, source_name=source_name, status=run.status.value, trigger=run.trigger,
        started_at=run.started_at, finished_at=run.finished_at, created_at=run.created_at, pages_crawled=run.pages_crawled,
        new_count=run.new_count, changed_count=run.changed_count, removed_count=run.removed_count,
        failed_count=run.failed_count, bytes_stored=run.bytes_stored, error=run.error, duration_seconds=dur,
    )
    return A.RunDetail(**data, log=run.log or []) if detail else A.RunOut(**data)


@router.get("/runs", response_model=Paginated[A.RunOut], dependencies=admin_only)
async def list_runs(
    source_id: uuid.UUID | None = None, status: str | None = None,
    page: int = Query(default=1, ge=1), size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    q = select(CrawlRun, Source.name).join(Source, CrawlRun.source_id == Source.id)
    if source_id:
        q = q.where(CrawlRun.source_id == source_id)
    if status:
        q = q.where(CrawlRun.status == status)
    total = (await session.execute(select(func.count()).select_from(q.order_by(None).subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(q.order_by(CrawlRun.created_at.desc()).limit(lim).offset(off))).all()
    return Paginated[A.RunOut](items=[_run_out(r, n) for r, n in rows], total=total, page=page, size=size)


@router.get("/runs/{run_id}", response_model=A.RunDetail, dependencies=admin_only)
async def get_run(run_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    row = (await session.execute(select(CrawlRun, Source.name).join(Source, CrawlRun.source_id == Source.id).where(CrawlRun.id == run_id))).first()
    if row is None:
        raise ApiError(404, "Run not found")
    return _run_out(row[0], row[1], detail=True)


# ---------------------------------------------------------------------------------------- content (courses, terms, subjects)

@router.get("/courses", dependencies=staff)
async def list_courses(session: AsyncSession = Depends(get_session)):
    courses = (await session.execute(select(Course).order_by(Course.name))).scalars().all()
    terms = (await session.execute(select(Term).order_by(Term.kind, Term.number))).scalars().all()
    by_course: dict[Any, list] = {}
    for t in terms:
        by_course.setdefault(t.course_id, []).append({"id": t.id, "slug": t.slug, "kind": t.kind.value, "number": t.number})
    return [
        {"id": c.id, "slug": c.slug, "name": c.name, "level": c.level, "scheme": c.scheme.value if c.scheme else None,
         "aliases": c.aliases, "description": c.description, "terms": by_course.get(c.id, [])}
        for c in courses
    ]


@router.patch("/courses/{course_id}", dependencies=admin_only)
async def patch_course(course_id: uuid.UUID, body: A.CoursePatch, actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    c = await session.get(Course, course_id)
    if c is None:
        raise ApiError(404, "Course not found")
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        setattr(c, k, v)
    await audit(session, actor, "course.update", "course", c.id, changes)
    await session.commit()
    return {"id": c.id, "slug": c.slug, "name": c.name}


@router.get("/subjects", dependencies=staff)
async def list_subjects(
    term_id: uuid.UUID | None = None, q: str | None = Query(default=None, max_length=100),
    page: int = Query(default=1, ge=1), size: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    stmt = select(Subject, Term.slug, Course.name).join(Term, Subject.term_id == Term.id).join(Course, Term.course_id == Course.id)
    if term_id:
        stmt = stmt.where(Subject.term_id == term_id)
    if q:
        stmt = stmt.where(Subject.name.ilike(f"%{q}%"))
    total = (await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(stmt.order_by(Course.name, Term.slug, Subject.name).limit(lim).offset(off))).all()
    items = [
        {"id": s.id, "slug": s.slug, "name": s.name, "paper_code": s.paper_code, "aliases": s.aliases,
         "term_id": s.term_id, "term_slug": ts, "course_name": cn}
        for s, ts, cn in rows
    ]
    return {"items": items, "total": total, "page": page, "size": size}


@router.post("/subjects", status_code=201)
async def create_subject(body: A.SubjectIn, actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    if await session.get(Term, body.term_id) is None:
        raise ApiError(400, "Unknown term")
    slug = slugify(body.name)
    if (await session.execute(select(Subject.id).where(Subject.term_id == body.term_id, Subject.slug == slug))).first():
        raise ApiError(409, "That subject already exists in this term")
    s = Subject(term_id=body.term_id, name=body.name.strip(), slug=slug, paper_code=body.paper_code)
    session.add(s)
    await session.flush()
    await audit(session, actor, "subject.create", "subject", s.id, {"name": s.name})
    await session.commit()
    return {"id": s.id, "slug": s.slug, "name": s.name}


@router.patch("/subjects/{subject_id}", dependencies=admin_only)
async def patch_subject(subject_id: uuid.UUID, body: A.SubjectPatch, actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    s = await session.get(Subject, subject_id)
    if s is None:
        raise ApiError(404, "Subject not found")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"]:
        new_slug = slugify(changes["name"])
        if new_slug != s.slug:
            if (await session.execute(select(Subject.id).where(Subject.term_id == s.term_id, Subject.slug == new_slug))).first():
                raise ApiError(409, "Another subject in this term already has that name")
            session.add(SlugRedirect(old_slug=s.slug, entity="subject", new_slug=new_slug))
            s.slug = new_slug
    for k, v in changes.items():
        setattr(s, k, v)
    await audit(session, actor, "subject.update", "subject", s.id, changes)
    await session.commit()
    return {"id": s.id, "slug": s.slug, "name": s.name}


# ---------------------------------------------------------------------------------------- overview & insights

async def _daily(session: AsyncSession, col, table_filter, days: int) -> list[dict]:
    since = _now() - timedelta(days=days)
    day = func.date_trunc("day", col)
    rows = (await session.execute(select(day, func.count()).where(col >= since, *table_filter).group_by(day).order_by(day))).all()
    have = {r[0].date().isoformat(): r[1] for r in rows}
    start = (since + timedelta(days=1)).date()
    return [
        {"date": (start + timedelta(days=i)).isoformat(), "count": have.get((start + timedelta(days=i)).isoformat(), 0)}
        for i in range(days)
    ]


async def _downloads_chart(session: AsyncSession, days: int) -> list[dict]:
    """Downloads per day: live for the recent days, from the stored daily summaries for older ones."""
    chart = await _daily(session, Event.created_at, [Event.type == "download_success"], days)
    reaches_archive, first_day = rollup.covers_archive(days)
    if reaches_archive:
        arc = await rollup.read_archive(first_day, rollup.raw_cutoff())
        archived = {r["day"]: r["n"] for r in arc.daily if r["type"] == "download_success"}
        for point in chart:
            if point["date"] < rollup.raw_cutoff().isoformat():
                point["count"] = archived.get(point["date"], 0)
    return chart


@router.get("/overview", dependencies=admin_only)
async def overview(days: int = Query(default=30, ge=1, le=90), session: AsyncSession = Depends(get_session)):
    now = _now()
    day_ago, week_ago = now - timedelta(days=1), now - timedelta(days=7)

    def count(*where, col=Paper.id):
        return select(func.count(col)).where(*where).scalar_subquery()

    last_run = (
        await session.execute(select(CrawlRun, Source.name).join(Source, CrawlRun.source_id == Source.id).order_by(CrawlRun.created_at.desc()).limit(1))
    ).first()
    # All the counts in ONE statement (one round trip to the database instead of about twenty: the database is far away).
    specs = {
        "papers_total": count(),
        "papers_published": count(Paper.status == PaperStatus.published),
        "review_queue": count(Paper.status == PaperStatus.pending_review),
        "papers_new_today": count(Paper.created_at >= day_ago),
        "papers_new_week": count(Paper.created_at >= week_ago),
        "missing_from_source": count(Paper.missing_from_source.is_(True)),
        "failed_runs_24h": count(CrawlRun.status == RunStatus.failed, CrawlRun.created_at >= day_ago, col=CrawlRun.id),
        # The all-time total comes from the papers' own counters: the event detail is deleted after a few days.
        "downloads_total": select(func.coalesce(func.sum(Paper.download_count), 0)).scalar_subquery(),
        "downloads_7d": count(Event.type == "download_success", Event.created_at >= week_ago, col=Event.id),
        "downloads_today": count(Event.type == "download_success", Event.created_at >= day_ago, col=Event.id),
        "searches_total": count(col=SearchLog.id),
        "searches_7d": count(SearchLog.created_at >= week_ago, col=SearchLog.id),
        "searches_today": count(SearchLog.created_at >= day_ago, col=SearchLog.id),
        "open_reports": count(Report.status == "open", col=Report.id),
        "notes_pending": count(Note.status == PaperStatus.pending_review, col=Note.id),
        "users_total": count(col=Profile.id),
        "chats_unread": count(ChatConversation.unread_by_admin > 0, col=ChatConversation.id),
        # One-to-one conversations have no ticket status; retain the KPI key for existing clients.
        "chats_open": count(col=ChatConversation.id),
        "indexed_pages": count(SeoPage.indexed.is_(True), col=SeoPage.url),
        "tracked_pages": count(col=SeoPage.url),
    }
    row = (await session.execute(select(*[v.label(k) for k, v in specs.items()]))).one()
    kpis = {k: int(row._mapping[k]) for k in specs}
    return {
        "kpis": kpis,
        "top_downloads": await ranked_downloads(session, days, limit=10),
        "top_searches": await ranked_searches(session, days, limit=10),
        "last_run": _run_out(last_run[0], last_run[1]).model_dump(mode="json") if last_run else None,
        "charts": {
            "new_papers": await _daily(session, Paper.created_at, [], days),
            "searches": await _daily(session, SearchLog.created_at, [], days),
            "downloads": await _downloads_chart(session, days),
        },
    }


@router.get("/insights/searches", dependencies=admin_only)
async def top_searches(days: int = Query(default=7, ge=1, le=90), limit: int = Query(default=50, ge=1, le=200), session: AsyncSession = Depends(get_session)):
    return await ranked_searches(session, days, limit)


@router.get("/insights/no-results", dependencies=admin_only)
async def no_results(days: int = Query(default=30, ge=1, le=180), limit: int = Query(default=50, ge=1, le=200), session: AsyncSession = Depends(get_session)):
    """Zero-result queries = content gaps."""
    return await ranked_searches(session, days, limit, only_no_results=True)


@router.get("/insights/downloads", dependencies=admin_only)
async def top_downloads(days: int = Query(default=30, ge=1, le=180), limit: int = Query(default=50, ge=1, le=200), session: AsyncSession = Depends(get_session)):
    return await ranked_downloads(session, days, limit)


@router.get("/seo/overview", dependencies=admin_only)
async def seo_overview(session: AsyncSession = Depends(get_session)):
    r = (
        await session.execute(
            select(
                func.count(), func.count().filter(SeoPage.indexed.is_(True)), func.count().filter(SeoPage.indexed.is_(False)),
                func.coalesce(func.sum(SeoPage.clicks), 0), func.coalesce(func.sum(SeoPage.impressions), 0),
                func.count().filter(func.cardinality(SeoPage.issues) > 0), func.max(SeoPage.last_checked),
                func.count().filter(SeoPage.indexed.is_(None)), func.count(SeoPage.impressions),
            )
        )
    ).one()
    sc = await seo.search_console_status(session)
    audit_state = await session.get(Setting, seo.PAGE_AUDIT_STATE)
    last_audited = audit_state.value.get("last_audited") if audit_state and isinstance(audit_state.value, dict) else r[6]
    has_performance = r[8] > 0 or sc.get("status") == "ok"
    return {"pages": r[0], "indexed": r[1], "not_indexed": r[2],
            "unknown": r[7], "pages_with_metrics": r[8],
            "clicks": int(r[3]) if has_performance else None,
            "impressions": int(r[4]) if has_performance else None,
            "pages_with_issues": r[5], "last_synced": sc.get("last_success"),
            "last_audited": last_audited, "search_console": sc}


@router.post("/seo/refresh", dependencies=admin_only)
async def refresh_seo_issues(session: AsyncSession = Depends(get_session)):
    return {"pages": await seo.refresh_page_issues(session)}


@router.post("/seo/sync", dependencies=admin_only)
async def sync_seo_metrics(session: AsyncSession = Depends(get_session)):
    result = await seo.sync_search_console(session)
    if "skipped" in result:
        raise ApiError(503, result["skipped"])
    if "error" in result:
        raise ApiError(502, result["error"])
    return result


@router.post("/seo/inspect", dependencies=[Depends(rate_limit("seo_inspect", 30, 60))])
async def inspect_seo_url(
    body: A.SeoInspectIn, actor: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    page = await session.get(SeoPage, body.url)
    if page is None:
        raise ApiError(404, "Tracked page not found")
    settings = get_settings()
    if not (settings.google_sc_credentials_json and settings.google_sc_site_url):
        raise ApiError(503, "Connect Search Console credentials and property before checking indexing")
    try:
        result = await seo.inspect_index_status(session, page)
    except Exception:  # noqa: BLE001 - retain previous status on credential/quota/API errors
        raise ApiError(502, "Google URL Inspection failed. Check credentials, property access and quota.") from None
    if not result["checked"]:
        raise ApiError(502, "Google returned no indexing verdict; the existing status was preserved")
    await audit(session, actor, "seo.inspect", "seo_page", body.url, {"indexed": result["indexed"], "verdict": result["verdict"]})
    await session.commit()
    return result


@router.get("/seo/pages", dependencies=admin_only)
async def seo_pages(
    sort: Literal["clicks", "impressions", "position", "ctr"] = "clicks",
    order: Literal["asc", "desc"] = "desc",
    page_type: str | None = None, indexed: bool | None = None,
    q: str | None = Query(default=None, max_length=300),
    issue: str | None = Query(default=None, max_length=80),
    index_status: Literal["indexed", "not_indexed", "unknown"] | None = None,
    page: int = Query(default=1, ge=1), size: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    stmt = select(SeoPage)
    if page_type:
        stmt = stmt.where(SeoPage.page_type == page_type)
    if indexed is not None:
        stmt = stmt.where(SeoPage.indexed.is_(indexed))
    if q and q.strip():
        stmt = stmt.where(SeoPage.url.ilike(f"%{q.strip()}%"))
    if issue:
        stmt = stmt.where(SeoPage.issues.any(issue))
    if index_status:
        stmt = stmt.where(SeoPage.indexed.is_({"indexed": True, "not_indexed": False, "unknown": None}[index_status]))
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    col = getattr(SeoPage, sort)
    off, lim = _page(page, size)
    rows = (await session.execute(stmt.order_by((col.asc() if order == "asc" else col.desc()).nulls_last(), SeoPage.url).limit(lim).offset(off))).scalars().all()
    slugs = [p.url.rstrip("/").rsplit("/", 1)[-1] for p in rows if p.page_type == "paper"]
    paper_ids = dict((await session.execute(select(Paper.slug, Paper.id).where(Paper.slug.in_(slugs)))).all()) if slugs else {}
    items = [{"url": p.url, "page_type": p.page_type, "indexed": p.indexed, "clicks": p.clicks, "impressions": p.impressions,
              "ctr": float(p.ctr) if p.ctr is not None else None, "position": float(p.position) if p.position is not None else None,
              "issues": p.issues, "last_checked": p.last_checked,
              "paper_id": paper_ids.get(p.url.rstrip("/").rsplit("/", 1)[-1]) if p.page_type == "paper" else None} for p in rows]
    return {"items": items, "total": total, "page": page, "size": size}


@router.get("/seo/issues", dependencies=admin_only)
async def seo_issues(session: AsyncSession = Depends(get_session)):
    """Issue type -> count and sample URLs."""
    rows = (await session.execute(select(SeoPage.url, SeoPage.issues).where(func.cardinality(SeoPage.issues) > 0))).all()
    grouped: dict[str, list[str]] = {}
    for url, issues in rows:
        for i in issues:
            grouped.setdefault(i, []).append(url)
    return [{"issue": k, "count": len(v), "sample": v[:10]} for k, v in sorted(grouped.items(), key=lambda kv: -len(kv[1]))]


# ---------------------------------------------------------------------------------------- users, settings, audit

@router.get("/users", response_model=Paginated[A.UserOut], dependencies=admin_only)
async def list_users(
    role: UserRole | None = None, q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1), size: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    stmt = select(Profile)
    if role:
        stmt = stmt.where(Profile.role == role)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Profile.display_name.ilike(like),
                Profile.email.ilike(like),
                Profile.college.ilike(like),
                cast(Profile.id, String).ilike(like),
            )
        )
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(stmt.order_by(Profile.created_at.desc()).limit(lim).offset(off))).scalars().all()
    items = [
        A.UserOut(id=u.id, display_name=u.display_name, email=u.email, role=u.role.value, is_banned=bool(u.is_banned), created_at=u.created_at)
        for u in rows
    ]
    return Paginated[A.UserOut](items=items, total=total, page=page, size=size)


@router.get("/users/{user_id}", response_model=A.UserDetail, dependencies=admin_only)
async def get_user(user_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    u = await session.get(Profile, user_id)
    if u is None:
        raise ApiError(404, "User not found")
    bookmarks = (await session.execute(select(func.count()).select_from(Bookmark).where(Bookmark.user_id == user_id))).scalar_one()
    notes = (await session.execute(select(func.count()).select_from(Note).where(Note.author_id == user_id))).scalar_one()
    return A.UserDetail(
        id=u.id, display_name=u.display_name, email=u.email, role=u.role.value, is_banned=bool(u.is_banned),
        created_at=u.created_at, avatar=u.avatar, phone=u.phone, college=u.college, state=u.state, city=u.city,
        course=u.course, bookmark_count=bookmarks, note_count=notes,
    )


@router.patch("/users/{user_id}", response_model=A.UserOut)
async def patch_user(user_id: uuid.UUID, body: A.UserPatch, actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    u = await session.get(Profile, user_id)
    if u is None:
        raise ApiError(404, "User not found")
    if user_id == actor.id and (body.role not in (None, "admin") or body.is_banned):
        raise ApiError(400, "You cannot demote or ban yourself")
    diff = {}
    if body.role is not None and u.role.value != body.role:
        diff["role"] = {"from": u.role.value, "to": body.role}
        u.role = UserRole(body.role)
    if body.is_banned is not None and bool(u.is_banned) != body.is_banned:
        diff["is_banned"] = {"from": bool(u.is_banned), "to": body.is_banned}
        u.is_banned = body.is_banned
    if diff:
        await audit(session, actor, "user.update", "user", u.id, diff)
    await session.commit()
    return A.UserOut(id=u.id, display_name=u.display_name, email=u.email, role=u.role.value, is_banned=bool(u.is_banned), created_at=u.created_at)


@router.get("/settings", dependencies=admin_only)
async def get_settings_(session: AsyncSession = Depends(get_session)):
    return {r.key: r.value for r in (await session.execute(select(Setting))).scalars()}


@router.put("/settings")
async def put_settings(body: dict[str, Any], actor: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    unknown = set(body) - SETTING_KEYS
    if unknown:
        raise ApiError(422, f"Unknown setting(s): {', '.join(sorted(unknown))}")
    if "auto_publish_confidence" in body and not (isinstance(body["auto_publish_confidence"], (int, float)) and 0 <= body["auto_publish_confidence"] <= 1):
        raise ApiError(422, "auto_publish_confidence must be between 0 and 1")
    if "anomaly_drop_ratio" in body and not (isinstance(body["anomaly_drop_ratio"], (int, float)) and 0 < body["anomaly_drop_ratio"] < 1):
        raise ApiError(422, "anomaly_drop_ratio must be between 0 and 1")
    if "download_access" in body:
        from app.services import download_policy

        body["download_access"] = download_policy.clean(body["download_access"])
        download_policy.forget()
    from sqlalchemy.dialects.postgresql import insert

    for k, v in body.items():
        stmt = insert(Setting).values(key=k, value=v)
        await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": stmt.excluded.value}))
    await audit(session, actor, "settings.update", "settings", ",".join(sorted(body)), body)
    await session.commit()
    return {r.key: r.value for r in (await session.execute(select(Setting))).scalars()}


@router.get("/audit-log", response_model=Paginated[A.AuditOut], dependencies=admin_only)
async def audit_log(
    entity: str | None = None, actor_id: uuid.UUID | None = None,
    page: int = Query(default=1, ge=1), size: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    q = select(AuditLog)
    if entity:
        q = q.where(AuditLog.entity == entity)
    if actor_id:
        q = q.where(AuditLog.actor_id == actor_id)
    total = (await session.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    off, lim = _page(page, size)
    rows = (await session.execute(q.order_by(AuditLog.id.desc()).limit(lim).offset(off))).scalars().all()
    items = [A.AuditOut(id=a.id, actor_id=a.actor_id, action=a.action, entity=a.entity, entity_id=a.entity_id, diff=a.diff, created_at=a.created_at) for a in rows]
    return Paginated[A.AuditOut](items=items, total=total, page=page, size=size)


# ---------------------------------------------------------------------------------------- cover pages (admin)

CoverWhich = Literal["front", "back"]


def _default_cover_path(which: str) -> Any:
    from pathlib import Path

    from app.core.config import ROOT

    p = Path(get_settings().cover_front_path if which == "front" else get_settings().cover_back_path)
    return p if p.is_absolute() else ROOT / p


@router.get("/covers", dependencies=admin_only)
async def covers_status(session: AsyncSession = Depends(get_session)):
    """Which front and back cover pages are in use, and how many stored papers they apply to."""
    spec = await covers.spec()
    out: dict[str, Any] = {}
    for which in ("front", "back"):
        meta = spec.get(which) if isinstance(spec.get(which), dict) else None
        default = _default_cover_path(which)
        out[which] = {
            "source": "custom" if meta else "default",
            "filename": meta.get("filename") if meta else default.name,
            "size": meta.get("size") if meta else (default.stat().st_size if default.exists() else None),
            "uploaded_at": meta.get("uploaded_at") if meta else None,
            "sha256": meta.get("sha256") if meta else None,
        }
    counts = (await session.execute(select(func.count().filter(File.needs_covers), func.count().filter(~File.needs_covers)).select_from(File))).one()
    out["applies_to"] = counts[0]  # stored papers whose covers are added when they are served
    out["fixed_in_file"] = counts[1]  # older papers that carry their covers inside the file
    return out


@router.post("/covers/{which}", dependencies=admin_only)
async def covers_upload(
    which: CoverWhich,
    file: UploadFile = FormFile(...),
    session: AsyncSession = Depends(get_session),
    actor: CurrentUser = Depends(require_admin),
):
    data = await file.read(covers.MAX_BYTES + 1)
    try:
        meta = await covers.save(which, data, file.filename or f"{which}.pdf", actor.email)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    await audit(session, actor, "covers.update", "covers", which, {"filename": meta["filename"], "size": meta["size"], "sha256": meta["sha256"]})
    await session.commit()
    return {"ok": True, "which": which, **{k: meta[k] for k in ("filename", "size", "uploaded_at", "sha256", "pages")}}


@router.delete("/covers/{which}", dependencies=admin_only)
async def covers_reset(which: CoverWhich, session: AsyncSession = Depends(get_session), actor: CurrentUser = Depends(require_admin)):
    had = await covers.reset(which)
    await audit(session, actor, "covers.reset", "covers", which, {"was_custom": had})
    await session.commit()
    return {"ok": True, "which": which, "was_custom": had}


@router.get("/covers/{which}/preview", dependencies=admin_only)
async def covers_preview(which: CoverWhich):
    """PNG of the cover in use (the uploaded one, or the shipped default)."""
    import pymupdf

    chosen = await covers.current_covers()
    pdf = chosen.front if which == "front" else chosen.back
    try:
        doc = pymupdf.open(stream=pdf, filetype="pdf") if pdf else pymupdf.open(_default_cover_path(which))
        with doc:
            page = doc[0]
            zoom = 640 / page.rect.width
            png = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")
    except Exception:  # noqa: BLE001
        raise ApiError(404, "Cover not available") from None
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})
