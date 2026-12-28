"""Public endpoints (docs/projectflow.md section 12). Everything here only exposes *published* content."""

from __future__ import annotations

import logging
import math
import re
import secrets
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from sqlalchemy import String, case, cast, exists, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import CurrentUser, get_current_user, get_optional_user, get_token_user
from app.core.errors import ApiError
from app.core.ratelimit import rate_limit
from app.core.security import TokenUser
from app.db.models import (
    Course,
    Exam,
    File,
    Note,
    Paper,
    PaperContent,
    Setting,
    PaperListing,
    PaperStatus,
    Report,
    SearchLog,
    SlugRedirect,
    Source,
    Subject,
    Term,
    University,
)
from app.db.session import get_session, get_session_factory
from app.schemas import public as S
from app.services import download_policy, notify
from app.services.chat import (
    append_user_message,
    find_user_conversation,
    load_conversation_messages,
)
from app.services.filesend import file_response, on_file_changed, storage_limit_reached
from app.services.queries import SUMMARY_COLUMNS, published_papers, to_summary, visible_papers
from app.services.search import SearchFilters, get_search_backend

router = APIRouter()
PUBLISHED = visible_papers()
log = logging.getLogger(__name__)
SITEMAP_PAGE_SIZE = 40_000


# ---------------------------------------------------------------------------------------- hierarchy

def _term_summary_row(row) -> S.TermSummary:
    m = row._mapping
    return S.TermSummary(
        slug=m["slug"], kind=m["kind"].value, number=m["number"],
        paper_count=m["paper_count"], subject_count=m["subject_count"],
    )


async def _university(session: AsyncSession, slug: str) -> University:
    uni = (await session.execute(select(University).where(University.slug == slug))).scalar_one_or_none()
    if uni is None:
        raise ApiError(404, "University not found")
    return uni


async def _course(session: AsyncSession, university: str, slug: str) -> Course:
    uni = await _university(session, university)
    c = (
        await session.execute(select(Course).where(Course.university_id == uni.id, Course.slug == slug))
    ).scalar_one_or_none()
    if c is None:
        raise ApiError(404, "Course not found")
    return c


async def _term(session: AsyncSession, course: Course, slug: str) -> Term:
    t = (await session.execute(select(Term).where(Term.course_id == course.id, Term.slug == slug))).scalar_one_or_none()
    if t is None:
        raise ApiError(404, "Term not found")
    return t


async def _university_total(session: AsyncSession, university_id) -> int:
    """Distinct papers: a paper listed under several courses counts once."""
    return (
        await session.execute(
            select(func.count(func.distinct(Paper.id))).select_from(PaperListing)
            .join(Paper, PaperListing.paper_id == Paper.id).join(Course, PaperListing.course_id == Course.id)
            .where(Course.university_id == university_id, PUBLISHED)
        )
    ).scalar_one()


async def _course_total(session: AsyncSession, course_id) -> int:
    return (
        await session.execute(
            select(func.count(func.distinct(Paper.id))).select_from(PaperListing)
            .join(Paper, PaperListing.paper_id == Paper.id).where(PaperListing.course_id == course_id, PUBLISHED)
        )
    ).scalar_one()


async def _term_summary(session: AsyncSession, term: Term) -> S.TermSummary:
    row = (
        await session.execute(
            select(
                func.count(func.distinct(Paper.id)).label("paper_count"),
                func.count(func.distinct(PaperListing.subject_id)).label("subject_count"),
            )
            .select_from(PaperListing)
            .join(Paper, PaperListing.paper_id == Paper.id)
            .where(PaperListing.term_id == term.id, PUBLISHED)
        )
    ).one()
    return S.TermSummary(
        slug=term.slug, kind=term.kind.value, number=term.number,
        paper_count=row.paper_count, subject_count=row.subject_count,
    )


@router.get("/universities", response_model=list[S.UniversityListItem])
async def list_universities(session: AsyncSession = Depends(get_session)):
    counts = dict(
        (
            await session.execute(
                select(Course.university_id, func.count(func.distinct(Paper.id)))
                .select_from(PaperListing).join(Paper, PaperListing.paper_id == Paper.id)
                .join(Course, PaperListing.course_id == Course.id).where(PUBLISHED)
                .group_by(Course.university_id)
            )
        ).all()
    )
    unis = (await session.execute(select(University).order_by(University.name))).scalars().all()
    per_course = (
        await session.execute(
            select(Course.university_id, Course.slug, Course.name, func.count(func.distinct(Paper.id)).label("n"))
            .select_from(PaperListing).join(Paper, PaperListing.paper_id == Paper.id)
            .join(Course, PaperListing.course_id == Course.id).where(PUBLISHED)
            .group_by(Course.id)
        )
    ).all()
    by_uni: dict = {}
    for uid, slug, name, n in per_course:
        by_uni.setdefault(uid, []).append(S.TopCourse(slug=slug, name=name, paper_count=n))
    out = []
    for u in unis:
        courses = sorted(by_uni.get(u.id, []), key=lambda c: -c.paper_count)
        out.append(S.UniversityListItem(
            slug=u.slug, name=u.name, website=u.website, description=u.description,
            paper_count=counts.get(u.id, 0), course_count=len(courses), top_courses=courses[:8],
        ))
    return sorted(out, key=lambda u: -u.paper_count)


@router.get("/universities/{slug}", response_model=S.UniversityDetail)
async def get_university(slug: str, session: AsyncSession = Depends(get_session)):
    uni = await _university(session, slug)
    counts = dict(
        (
            await session.execute(
                select(PaperListing.course_id, func.count(func.distinct(Paper.id)))
                .select_from(PaperListing).join(Paper, PaperListing.paper_id == Paper.id)
                .where(PUBLISHED, PaperListing.course_id.is_not(None))
                .group_by(PaperListing.course_id)
            )
        ).all()
    )
    courses = (await session.execute(select(Course).where(Course.university_id == uni.id))).scalars().all()
    items = [
        S.CourseSummary(
            slug=c.slug, name=c.name, level=c.level, scheme=c.scheme.value if c.scheme else None,
            description=c.description, paper_count=counts.get(c.id, 0),
        )
        for c in courses
    ]
    items = [c for c in items if c.paper_count > 0]  # courses without papers are not shown
    items.sort(key=lambda c: (-c.paper_count, c.name))
    return S.UniversityDetail(
        slug=uni.slug, name=uni.name, website=uni.website, description=uni.description,
        paper_count=await _university_total(session, uni.id), courses=items,
    )


@router.get("/courses/{university}/{course}", response_model=S.CourseDetail)
async def get_course(university: str, course: str, session: AsyncSession = Depends(get_session)):
    c = await _course(session, university, course)
    rows = (
        await session.execute(
            select(
                Term.slug, Term.kind, Term.number,
                func.count(func.distinct(Paper.id)).label("paper_count"),
                func.count(func.distinct(PaperListing.subject_id)).label("subject_count"),
            )
            .select_from(Term)
            .join(PaperListing, PaperListing.term_id == Term.id)
            .join(Paper, PaperListing.paper_id == Paper.id)
            .where(Term.course_id == c.id, PUBLISHED)
            .group_by(Term.id)
            .order_by(Term.kind, Term.number)
        )
    ).all()
    years = (
        await session.execute(select(func.min(Paper.year), func.max(Paper.year)).select_from(PaperListing)
            .join(Paper, PaperListing.paper_id == Paper.id).where(PaperListing.course_id == c.id, PUBLISHED))
    ).one()
    terms = [_term_summary_row(r) for r in rows]
    uni = await session.get(University, c.university_id)
    return S.CourseDetail(
        university_slug=uni.slug, university_name=uni.name,
        slug=c.slug, name=c.name, level=c.level, scheme=c.scheme.value if c.scheme else None,
        description=c.description, paper_count=await _course_total(session, c.id),
        year_min=years[0], year_max=years[1], terms=terms,
    )


async def _subject_rows(session: AsyncSession, term: Term) -> list[S.SubjectSummary]:
    rows = (
        await session.execute(
            select(
                Subject.slug, Subject.name, Subject.paper_code,
                func.count(func.distinct(Paper.id)).label("paper_count"),
                func.min(Paper.year).label("year_min"), func.max(Paper.year).label("year_max"),
            )
            .select_from(Subject)
            .join(PaperListing, PaperListing.subject_id == Subject.id)
            .join(Paper, PaperListing.paper_id == Paper.id)
            .where(Subject.term_id == term.id, PUBLISHED)
            .group_by(Subject.id)
            .order_by(Subject.name)
        )
    ).all()
    return [S.SubjectSummary(**r._mapping) for r in rows]


@router.get("/terms/{university}/{course}/{term}", response_model=S.TermDetail)
async def get_term(university: str, course: str, term: str, session: AsyncSession = Depends(get_session)):
    c = await _course(session, university, course)
    t = await _term(session, c, term)
    subjects = await _subject_rows(session, t)
    years = [y for s in subjects for y in (s.year_min, s.year_max) if y]
    uni = await session.get(University, c.university_id)
    return S.TermDetail(
        university=S.NameSlug(slug=uni.slug, name=uni.name),
        course=S.NameSlug(slug=c.slug, name=c.name),
        term=await _term_summary(session, t),
        paper_count=sum(s.paper_count for s in subjects),
        year_min=min(years) if years else None, year_max=max(years) if years else None,
        subjects=subjects,
    )


@router.get("/subjects/{university}/{course}/{term}/{subject}", response_model=S.SubjectDetail)
async def get_subject(
    university: str, course: str, term: str, subject: str, session: AsyncSession = Depends(get_session)
):
    c = await _course(session, university, course)
    t = await _term(session, c, term)
    subj = (
        await session.execute(select(Subject).where(Subject.term_id == t.id, Subject.slug == subject))
    ).scalar_one_or_none()
    if subj is None:
        raise ApiError(404, "Subject not found")
    rows = (
        await session.execute(
            published_papers()
            .join(PaperListing, PaperListing.paper_id == Paper.id)
            .where(PaperListing.subject_id == subj.id)
            .order_by(Paper.year.desc().nulls_last(), Paper.title)
        )
    ).all()
    papers = [to_summary(r) for r in rows]
    years = [p.year for p in papers if p.year]
    uni = await session.get(University, c.university_id)
    return S.SubjectDetail(
        university=S.NameSlug(slug=uni.slug, name=uni.name),
        course=S.NameSlug(slug=c.slug, name=c.name),
        term=await _term_summary(session, t),
        subject=S.SubjectSummary(
            slug=subj.slug, name=subj.name, paper_code=subj.paper_code, paper_count=len(papers),
            year_min=min(years) if years else None, year_max=max(years) if years else None,
        ),
        papers=papers,
    )


# ---------------------------------------------------------------------------------------- papers

Sort = Literal["relevance", "latest", "year", "popular"]


@router.get("/papers", response_model=S.Paginated[S.PaperSummary])
async def list_papers(
    course: str | None = None,
    exam: str | None = None,
    term: str | None = None,
    subject: str | None = None,
    year: int | None = Query(default=None, ge=1900, le=2100),
    kind: S.PaperKind | None = None,
    q: str | None = Query(default=None, max_length=120),
    sort: Sort = "latest",
    page: int = Query(default=1, ge=1, le=1000),
    size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    f = SearchFilters(q=q or "", course=course, exam=exam, term=term, subject=subject, year=year, kind=kind, sort=sort)
    items, total, _ = await get_search_backend().search(session, f, page, size, with_facets=False)
    return S.Paginated[S.PaperSummary](items=items, total=total, page=page, size=size)


def _excerpt(text: str | None, limit: int = 1200) -> str | None:
    if not text or not text.strip():
        return None
    clean = re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", text.strip()))
    if len(clean) <= limit:
        return clean
    return clean[:limit].rsplit(" ", 1)[0] + "…"


@router.get("/papers/{slug}", response_model=S.PaperDetail)
async def get_paper(slug: str, session: AsyncSession = Depends(get_session)):
    row = (
        await session.execute(
            published_papers(
                *SUMMARY_COLUMNS,
                Paper.id, Paper.subject_id, Paper.term_id, Paper.meta_title, Paper.meta_description, Paper.meta_keywords,
                Paper.content_text, Paper.rights_status, Paper.view_count,
                Paper.published_at, File.pages.label("pages"), File.size_bytes.label("size_bytes"),
            ).where(Paper.slug == slug)
        )
    ).first()
    if row is None:
        raise ApiError(404, "Paper not found")
    m = row._mapping
    base = to_summary(row)

    if m["subject_id"] is not None:
        same = Paper.subject_id == m["subject_id"]
        near = (Paper.term_id == m["term_id"]) & (Paper.subject_id != m["subject_id"])
    else:  # exam papers: same exam section = other years, same exam = related
        exam_id = (await session.execute(select(Paper.exam_id, Paper.section).where(Paper.id == m["id"]))).one()
        same = (Paper.exam_id == exam_id[0]) & (Paper.section == exam_id[1])
        near = (Paper.exam_id == exam_id[0]) & (Paper.section != exam_id[1])
    # Links between papers are spread over the whole catalogue, so every page gets crawled and none is a dead end:
    # "other years" are the papers nearest in year to this one (not always the newest 12), and "related" papers are a
    # stable, per-paper mix (the same paper always shows the same ones) instead of the same newest 6 on every page.
    year_gap = func.abs(Paper.year - m["year"]) if m["year"] is not None else literal(0)
    other_years = (
        await session.execute(
            published_papers()
            .where(same, Paper.id != m["id"])
            .order_by(year_gap.asc().nulls_last(), Paper.year.desc().nulls_last(), Paper.id)
            .limit(12)
        )
    ).all()
    # school board papers: prefer the same class (the slug carries "class-9" and so on)
    cls = re.search(r"class-(\d+)-", m["slug"])
    same_class = case((Paper.slug.like(f"%class-{cls.group(1)}-%"), 0), else_=1) if cls else literal(0)
    related_q = (
        published_papers()
        .where(near, Paper.id != m["id"])
        .order_by(same_class, func.md5(func.concat(cast(Paper.id, String), str(m["id"]))))
        .limit(6)
    )
    related = (await session.execute(related_q)).all()
    article_row = await session.get(PaperContent, m["id"])
    # Where the paper was originally published (the site's name and home page only, never the file's own address).
    src = (
        await session.execute(
            select(Source.name, Source.base_url).join(Paper, Paper.source_id == Source.id).where(Paper.id == m["id"])
        )
    ).first()
    source_site = src[1].replace("https://", "").replace("http://", "").strip("/") if src and src[1] else None

    return S.PaperDetail(
        **base.model_dump(),
        meta_title=m["meta_title"], meta_description=m["meta_description"], meta_keywords=m["meta_keywords"] or [],
        pdf_pages=m["pages"], pdf_size_bytes=m["size_bytes"], file_available=m["size_bytes"] is not None,
        content_excerpt=_excerpt(m["content_text"]), rights_status=m["rights_status"].value,
        pages=m["pages"], view_count=m["view_count"],
        published_at=m["published_at"],
        related=[to_summary(r) for r in related], other_years=[to_summary(r) for r in other_years],
        article=article_row.content if article_row else None,
        source_site=source_site, source_url=src[1] if src else None,
        indexable=bool(article_row) or len((m["content_text"] or "").strip()) >= MIN_INDEXABLE_TEXT
        or m["slug"] in await _protected_slugs(session),
    )


@router.get("/redirects/{entity}/{slug}", response_model=S.RedirectOut)
async def get_redirect(entity: Literal["paper"], slug: str, session: AsyncSession = Depends(get_session)):
    """Renamed slugs: the frontend 301s `old -> new` (docs/projectflow.md section 10)."""
    row = (
        await session.execute(select(SlugRedirect).where(SlugRedirect.old_slug == slug, SlugRedirect.entity == entity))
    ).scalar_one_or_none()
    if row is None:
        raise ApiError(404, "No redirect")
    return S.RedirectOut(new_slug=row.new_slug, entity=entity)


@router.get("/download-policy")
async def download_policy_(response: Response):
    """How many papers a visitor without an account may download (the website reads this to count them)."""
    response.headers["Cache-Control"] = "public, max-age=30"
    p = await download_policy.get()
    guest_allowed = p["free_enabled"] and not (p["login_on_storage_error"] and storage_limit_reached())
    return {"free_count": p["free_count"] if guest_allowed else 0}


@router.get("/papers/{slug}/download", dependencies=[Depends(rate_limit("download", 30, 60))])
async def download_paper(
    slug: str,
    request: Request,
    inline: bool = False,
    session: AsyncSession = Depends(get_session),
    user: TokenUser | None = Depends(get_token_user),
):
    # Downloads need an account, with one exception: the website counts each visitor's first free downloads itself and then
    # asks the API with this shared-secret header (the same secret that protects page revalidation).
    free_pass = request.headers.get("x-free-download") or ""
    secret = get_settings().revalidate_secret
    free_ok = bool(secret) and secrets.compare_digest(free_pass, secret)
    if user is not None and not inline:
        wait = download_policy.hourly_wait(user.id, (await download_policy.get())["per_hour"])
        if wait:
            minutes = max(1, -(-wait // 60))
            raise ApiError(429, f"You have reached the limit of {(await download_policy.get())['per_hour']} downloads per hour. "
                                f"Please try again in {minutes} minute{'s' if minutes != 1 else ''}.", headers={"Retry-After": str(wait)})
    if user is None and not inline:
        policy = await download_policy.get()  # the admin's Settings -> Downloads before login
        no_free = not free_ok or not policy["free_enabled"] or policy["free_count"] < 1
        # Also when storage refused a request today: no free downloads until 00:00 UTC (Backblaze's allowance resets).
        if no_free or (policy["login_on_storage_error"] and storage_limit_reached()):
            raise ApiError(401, "Sign in to download", headers={"WWW-Authenticate": "Bearer"})
    # Which paper and which stored file: remembered for a short while, so a repeat request does no database work.
    now = time.monotonic()
    found = _file_lookup.get(slug)
    if found and now - found[0] < FILE_LOOKUP_SECONDS:
        _, paper_slug, file = found
    else:
        # Paper and its file in one query: every extra round trip to the database costs time the visitor waits.
        row = (
            await session.execute(
                select(Paper.slug, File.id, File.r2_key, File.needs_covers, File.backup_telegram_file_id, File.sha256, File.in_new_bucket, File.in_third_bucket)
                .select_from(Paper).outerjoin(File, File.id == Paper.file_id)
                .where(Paper.slug == slug, PUBLISHED)
            )
        ).first()
        if row is None:
            raise ApiError(404, "Paper not found")
        paper_slug = row[0]
        file = _StoredFile(row[1], row[2], bool(row[3]), row[4], row[5], bool(row[6]), bool(row[7])) if row[1] is not None else None
        if len(_file_lookup) > 5000:
            _file_lookup.clear()
        _file_lookup[slug] = (now, paper_slug, file)

    # The lookup is done: give the database connection back now. The session otherwise stays checked out until the whole
    # PDF has been sent to the visitor's phone, and a few dozen slow downloads would use up every connection.
    await session.close()

    # Only our own stored copy is ever served: the source site's address is never handed to a visitor. A paper whose
    # file has not been branded and stored yet is filled in by the nightly sync.
    if file is None:
        raise ApiError(404, "This PDF is being prepared. Please check back soon.")
    response = await file_response(
        file, filename=f"{paper_slug}.pdf", inline=inline, allow_backup=not inline,
        ttl=300 if inline else get_settings().download_url_ttl_seconds,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@dataclass(frozen=True)
class _StoredFile:
    """What serving a PDF needs to know about its file (a plain copy, so it can be kept between requests)."""

    id: object
    r2_key: str
    needs_covers: bool
    backup_telegram_file_id: str | None
    sha256: str | None = None
    in_new_bucket: bool = False
    in_third_bucket: bool = False


FILE_LOOKUP_SECONDS = 30
_file_lookup: dict[str, tuple[float, str, _StoredFile | None]] = {}
on_file_changed(_file_lookup.clear)  # a replaced file must not be served from a stale lookup


# ---------------------------------------------------------------------------------------- catalog & notes

@router.get("/features")
async def features():
    """What this deployment can do, so the site can hide features instead of letting them fail."""
    store = get_settings().store_files
    return {"uploads": store, "stored_files": store, "link_only_mode": not store}


@router.get("/catalog", response_model=list[S.CatalogCourse])
async def catalog(session: AsyncSession = Depends(get_session)):
    """Every course with all of its terms (published or not): the options for the upload form."""
    courses = (await session.execute(select(Course).order_by(Course.name))).scalars().all()
    terms = (await session.execute(select(Term).order_by(Term.kind, Term.number))).scalars().all()
    by: dict = {}
    for t in terms:
        by.setdefault(t.course_id, []).append(S.CatalogTerm(id=str(t.id), slug=t.slug, kind=t.kind.value, number=t.number))
    return [S.CatalogCourse(id=str(c.id), slug=c.slug, name=c.name, level=c.level, terms=by.get(c.id, [])) for c in courses]


def _note_select():
    return (
        select(Note, Subject.name, Term.slug, Course.name, Course.slug)
        .select_from(Note)
        .outerjoin(Subject, Note.subject_id == Subject.id)
        .outerjoin(Term, Subject.term_id == Term.id)
        .outerjoin(Course, Term.course_id == Course.id)
        .where(Note.status == PaperStatus.published)
    )


def _note_out(row) -> S.NoteSummary:
    n, subject, term_slug, course_name, course_slug = row
    return S.NoteSummary(
        slug=n.slug, title=n.title, description=n.description, course_name=course_name, course_slug=course_slug,
        term_slug=term_slug, subject_name=subject, created_at=n.created_at,
    )


@router.get("/notes", response_model=S.Paginated[S.NoteSummary])
async def list_notes(
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1, le=500),
    size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    stmt = _note_select()
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Note.title.ilike(like), Note.description.ilike(like), Subject.name.ilike(like)))
    total = (await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))).scalar_one()
    rows = (await session.execute(stmt.order_by(Note.created_at.desc()).limit(size).offset((page - 1) * size))).all()
    return S.Paginated[S.NoteSummary](items=[_note_out(r) for r in rows], total=total, page=page, size=size)


@router.get("/notes/{slug}", response_model=S.NoteSummary)
async def get_note(slug: str, session: AsyncSession = Depends(get_session)):
    row = (await session.execute(_note_select().where(Note.slug == slug))).first()
    if row is None:
        raise ApiError(404, "Note not found")
    return _note_out(row)


@router.get("/notes/{slug}/download", dependencies=[Depends(rate_limit("download", 30, 60))])
async def download_note(slug: str, inline: bool = False, session: AsyncSession = Depends(get_session)):
    note = (await session.execute(select(Note).where(Note.slug == slug, Note.status == PaperStatus.published))).scalar_one_or_none()
    file = await session.get(File, note.file_id) if note and note.file_id else None
    if note is None or file is None:
        raise ApiError(404, "Note not found")
    return await file_response(file, filename=f"{note.slug}.pdf", inline=inline, allow_backup=not inline)


@router.post("/contact", response_model=S.ReportOut, status_code=201, dependencies=[Depends(rate_limit("contact", 30, 3600))])
async def contact(body: S.ContactIn, session: AsyncSession = Depends(get_session), user: CurrentUser = Depends(get_current_user)):
    """Contact messages belong to the signed-in account, regardless of submitted identity fields."""
    conv, _ = await append_user_message(
        session,
        user_id=user.id,
        email=user.email,
        name=user.display_name,
        text=body.message,
    )
    return S.ReportOut(id=str(conv.id), status="open")


@router.get("/chat", response_model=S.GuestChatStateOut, dependencies=[Depends(rate_limit("chat_read", 240, 60))])
async def get_guest_chat(
    mark_read: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
):
    """Fetch only the authenticated account's conversation."""
    conv = await find_user_conversation(session, user.id, lock=mark_read)
    if conv is None:
        return S.GuestChatStateOut()

    msgs = await load_conversation_messages(session, conv.id)
    if mark_read and conv.unread_by_guest > 0:
        conv.unread_by_guest = 0
        await session.commit()
    return S.GuestChatStateOut(
        conversation_id=conv.id,
        guest_name=conv.guest_name,
        guest_email=conv.guest_email,
        unread_by_guest=conv.unread_by_guest,
        messages=[
            S.ChatMessageOut(
                id=m.id,
                sender="admin" if m.sender == "admin" else "guest",
                text=m.text,
                created_at=m.created_at,
            )
            for m in msgs
        ],
    )


@router.post("/chat/messages", response_model=S.GuestChatStateOut, status_code=201, dependencies=[Depends(rate_limit("chat_send", 60, 60))])
async def send_guest_chat_message(
    body: S.GuestSendMessageIn,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
):
    """Send using the account identity supplied by authentication, never by the browser."""
    conv, msgs = await append_user_message(
        session,
        user_id=user.id,
        email=user.email,
        name=user.display_name,
        text=body.text,
    )
    return S.GuestChatStateOut(
        conversation_id=conv.id,
        guest_name=conv.guest_name,
        guest_email=conv.guest_email,
        unread_by_guest=conv.unread_by_guest,
        messages=[
            S.ChatMessageOut(
                id=m.id,
                sender="admin" if m.sender == "admin" else "guest",
                text=m.text,
                created_at=m.created_at,
            )
            for m in msgs
        ],
    )


@router.post("/chat/read", status_code=204, dependencies=[Depends(rate_limit("chat_read", 120, 60))])
async def mark_guest_chat_read(
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
):
    conv = await find_user_conversation(session, user.id, lock=True)
    if conv and conv.unread_by_guest > 0:
        conv.unread_by_guest = 0
        await session.commit()


@router.get("/contact/my", response_model=list[S.UserSupportMessage], dependencies=[Depends(rate_limit("contact_my", 60, 3600))])
async def get_my_contact_messages(
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
):
    conv = await find_user_conversation(session, user.id)
    if not conv:
        return []
    msgs = await load_conversation_messages(session, conv.id)
    return [
        S.UserSupportMessage(
            id=m.id,
            reason="support_chat",
            details=f"{conv.guest_name or 'Guest'}: {m.text}" if m.sender == "guest" else f"[Admin Reply]: {m.text}",
            status="open",
            created_at=m.created_at,
        )
        for m in msgs
    ]


# ---------------------------------------------------------------------------------------- search

async def _record_search_log(
    query: str | None,
    filters: dict[str, object],
    results_count: int,
    user_id: object | None,
) -> None:
    try:
        async with get_session_factory()() as bg_session:
            bg_session.add(
                SearchLog(
                    query=query,
                    filters=filters,
                    results_count=results_count,
                    user_id=user_id,
                )
            )
            await bg_session.commit()
    except Exception:
        log.debug("Failed to persist search log", exc_info=True)


@router.get("/search", response_model=S.SearchResponse, dependencies=[Depends(rate_limit("search", 60, 60))])
async def search(
    background: BackgroundTasks,
    q: str = Query(default="", max_length=120),
    course: str | None = None,
    exam: str | None = None,
    term: str | None = None,
    subject: str | None = None,
    year: int | None = Query(default=None, ge=1900, le=2100),
    kind: S.PaperKind | None = None,
    page: int = Query(default=1, ge=1, le=500),
    size: int = Query(default=20, ge=1, le=50),
    suggest_only: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    user: CurrentUser | None = Depends(get_optional_user),
):
    backend = get_search_backend()
    # Autocomplete requests (suggest_only=true, or legacy SearchBar size==1 calls with no filters)
    # skip full COUNT/SELECT/facet scans and return suggestions directly from the cached catalog.
    if suggest_only or (
        size == 1 and page == 1 and bool(q.strip()) and not any((course, exam, term, subject, year, kind))
    ):
        suggestions = await backend.suggest(session, q) if q.strip() else []
        return S.SearchResponse(
            items=[],
            total=0,
            page=1,
            size=size,
            facets=S.Facets(exams=[], courses=[], years=[], kinds=[]),
            suggestions=suggestions,
        )

    f = SearchFilters(q=q, course=course, exam=exam, term=term, subject=subject, year=year, kind=kind, sort="relevance")
    items, total, facets = await backend.search(session, f, page, size)
    suggestions = await backend.suggest(session, q) if q.strip() and total == 0 else []
    if (q.strip() or course or exam or year or kind) and page == 1 and size > 1:
        filters_meta = {
            k: v for k, v in dict(course=course, exam=exam, term=term, subject=subject, year=year, kind=kind).items() if v
        }
        background.add_task(
            _record_search_log,
            q.strip()[:200] or None,
            filters_meta,
            total,
            user.id if user else None,
        )
    return S.SearchResponse(items=items, total=total, page=page, size=size, facets=facets, suggestions=suggestions)


# ---------------------------------------------------------------------------------------- reports

@router.post(
    "/reports", response_model=S.ReportOut, status_code=201, dependencies=[Depends(rate_limit("report", 5, 3600))]
)
async def create_report(body: S.ReportIn, background: BackgroundTasks, session: AsyncSession = Depends(get_session)):
    paper_id = None
    if body.paper_slug:
        paper_id = (await session.execute(select(Paper.id).where(Paper.slug == body.paper_slug))).scalar_one_or_none()
    report = Report(paper_id=paper_id, reason=body.reason, details=body.details, email=str(body.email))
    session.add(report)
    await session.commit()
    if body.reason == "takedown":
        # Immediate alert (docs/projectflow.md section 14).
        background.add_task(
            notify.alert, "Takedown request received", f"{body.email}: {body.details[:300]} (paper: {body.paper_slug or 'n/a'})"
        )
    return S.ReportOut(id=str(report.id), status=report.status or "open")


# ---------------------------------------------------------------------------------------- sitemaps

SitemapType = Literal["papers", "subjects", "courses", "notes", "exams"]

# A paper page is "substantial" when it has a written overview or enough text extracted from the PDF. Everything
# else is a title plus a download button; it stays reachable but is kept out of the sitemap and marked noindex.
MIN_INDEXABLE_TEXT = 300


PROTECTED_KEY = "seo_protected_slugs"  # papers Google already showed in search (Nov-Dec 2026); never noindexed
_protected_cache: tuple[float, frozenset[str]] = (0.0, frozenset())


def _protected_slugs_sq():
    return select(func.jsonb_array_elements_text(Setting.value).label("slug")).where(Setting.key == PROTECTED_KEY)


def _substantial():
    return or_(
        exists().where(PaperContent.paper_id == Paper.id),
        func.length(func.coalesce(Paper.content_text, "")) >= MIN_INDEXABLE_TEXT,
        Paper.slug.in_(_protected_slugs_sq()),
    )


async def _protected_slugs(session: AsyncSession) -> frozenset[str]:
    global _protected_cache
    if time.monotonic() - _protected_cache[0] < 600:
        return _protected_cache[1]
    row = await session.get(Setting, PROTECTED_KEY)
    slugs = frozenset(row.value) if row and isinstance(row.value, list) else frozenset()
    _protected_cache = (time.monotonic(), slugs)
    return slugs


def _entries_query(kind: str):
    """(path expression, lastmod expression, FROM-ready select) per sitemap type."""
    if kind == "papers":
        path = case(
            (Paper.course_id.is_(None) & Paper.exam_id.is_not(None), func.concat("/exams/", Exam.slug, "/", Paper.slug)),
            else_=func.concat("/papers/", Paper.slug),
        )
        return (
            select(path.label("path"), Paper.updated_at.label("lastmod"))
            .select_from(Paper).outerjoin(Exam, Paper.exam_id == Exam.id).where(PUBLISHED, _substantial())
        )
    if kind == "subjects":
        return (
            select(
                func.concat("/universities/", University.slug, "/", Course.slug, "/", Term.slug, "/", Subject.slug).label("path"),
                func.max(Paper.updated_at).label("lastmod"),
            )
            .select_from(Paper).join(Subject, Paper.subject_id == Subject.id)
            .join(Term, Subject.term_id == Term.id).join(Course, Term.course_id == Course.id)
            .join(University, Course.university_id == University.id)
            .where(PUBLISHED, _substantial()).group_by(University.slug, Course.slug, Term.slug, Subject.slug)
        )
    if kind == "courses":
        courses = (
            select(func.concat("/universities/", University.slug, "/", Course.slug).label("path"), func.max(Paper.updated_at).label("lastmod"))
            .select_from(Paper).join(Course, Paper.course_id == Course.id)
            .join(University, Course.university_id == University.id).where(PUBLISHED, _substantial()).group_by(University.slug, Course.slug)
        )
        terms = (
            select(
                func.concat("/universities/", University.slug, "/", Course.slug, "/", Term.slug).label("path"),
                func.max(Paper.updated_at).label("lastmod"),
            )
            .select_from(Paper).join(Term, Paper.term_id == Term.id).join(Course, Term.course_id == Course.id)
            .join(University, Course.university_id == University.id)
            .where(PUBLISHED, _substantial()).group_by(University.slug, Course.slug, Term.slug)
        )
        return courses.union_all(terms)
    if kind == "exams":
        return (
            select(func.concat("/exams/", Exam.slug).label("path"), func.max(Paper.updated_at).label("lastmod"))
            .select_from(Paper).join(Exam, Paper.exam_id == Exam.id).where(PUBLISHED).group_by(Exam.slug)
        )
    return select(func.concat("/notes/", Note.slug).label("path"), Note.created_at.label("lastmod")).where(
        Note.status == PaperStatus.published
    )


@router.get("/seo/sitemap/{type}", response_model=S.SitemapPage)
async def sitemap(type: SitemapType, page: int = Query(default=1, ge=1), session: AsyncSession = Depends(get_session)):
    sub = _entries_query(type).subquery()
    total = (await session.execute(select(func.count()).select_from(sub))).scalar_one()
    rows = (
        await session.execute(
            select(sub.c.path, sub.c.lastmod).order_by(sub.c.path).limit(SITEMAP_PAGE_SIZE).offset((page - 1) * SITEMAP_PAGE_SIZE)
        )
    ).all()
    return S.SitemapPage(
        items=[S.SitemapEntry(path=r.path, lastmod=r.lastmod) for r in rows],
        total_pages=max(1, math.ceil(total / SITEMAP_PAGE_SIZE)),
    )


# ---------------------------------------------------------------------------------------- exams & boards

def _exam_summary(row) -> S.ExamSummary:
    m = row._mapping
    return S.ExamSummary(
        slug=m["slug"], name=m["name"], kind=m["kind"], source_url=m["source_url"], paper_count=m["paper_count"],
        year_min=m["year_min"], year_max=m["year_max"],
    )


def _exam_stats():
    return (
        select(
            Exam.slug, Exam.name, Exam.kind, Exam.source_url,
            func.count(func.distinct(Paper.id)).label("paper_count"),
            func.min(Paper.year).label("year_min"), func.max(Paper.year).label("year_max"),
        )
        .select_from(Exam)
        .outerjoin(PaperListing, PaperListing.exam_id == Exam.id)
        .outerjoin(Paper, (Paper.id == PaperListing.paper_id) & PUBLISHED)
        .group_by(Exam.id)
    )


@router.get("/exams", response_model=list[S.ExamSummary])
async def list_exams(kind: Literal["exam", "board", "university_site"] | None = None, session: AsyncSession = Depends(get_session)):
    stmt = _exam_stats()
    if kind:
        stmt = stmt.where(Exam.kind == kind)
    rows = (await session.execute(stmt.order_by(func.count(func.distinct(Paper.id)).desc(), Exam.name))).all()
    return [_exam_summary(r) for r in rows]


@router.get("/exams/{slug}", response_model=S.ExamDetail)
async def get_exam(slug: str, session: AsyncSession = Depends(get_session)):
    row = (await session.execute(_exam_stats().where(Exam.slug == slug))).first()
    if row is None:
        raise ApiError(404, "Exam not found")
    papers = (
        await session.execute(
            published_papers()
            .join(PaperListing, PaperListing.paper_id == Paper.id)
            .where(PaperListing.exam_id == (select(Exam.id).where(Exam.slug == slug)).scalar_subquery())
            .add_columns(PaperListing.section.label("listing_section"), PaperListing.position)
            .order_by(PaperListing.section, PaperListing.position)
        )
    ).all()
    sections: dict[str, list[S.PaperSummary]] = {}
    for r in papers:
        sections.setdefault(r._mapping["listing_section"] or "Papers", []).append(to_summary(r))
    return S.ExamDetail(
        **_exam_summary(row).model_dump(),
        sections=[S.ExamSection(name=n, paper_count=len(p), papers=p) for n, p in sections.items()],
    )


@router.get("/updates")
async def get_exam_updates(response: Response):
    """Recent exam headlines (timetables, results, notices) for the Updates page, grouped by topic."""
    from app.services import updates

    out = []
    for key, (label, _, _) in updates.TOPICS.items():
        out.append({"key": key, "label": label, "items": await updates.get_updates(key)})
    response.headers["Cache-Control"] = "public, s-maxage=1800, stale-while-revalidate=3600"
    return {"topics": out}


@router.get("/stats")
async def stats(session: AsyncSession = Depends(get_session)):
    """Site-wide totals for the home page. Distinct papers, so cross-listed papers count once."""

    async def one(sql_where):
        return (await session.execute(select(func.count(func.distinct(Paper.id))).select_from(Paper).where(PUBLISHED, *sql_where))).scalar_one()

    university = (
        await session.execute(
            select(func.count(func.distinct(Paper.id))).select_from(PaperListing)
            .join(Paper, PaperListing.paper_id == Paper.id).where(PUBLISHED, PaperListing.course_id.is_not(None))
        )
    ).scalar_one()

    async def exam_kind(kind: str) -> int:
        return (
            await session.execute(
                select(func.count(func.distinct(Paper.id))).select_from(PaperListing)
                .join(Paper, PaperListing.paper_id == Paper.id).join(Exam, PaperListing.exam_id == Exam.id)
                .where(PUBLISHED, Exam.kind == kind)
            )
        ).scalar_one()

    courses = (await session.execute(select(func.count(func.distinct(PaperListing.course_id))).where(PaperListing.course_id.is_not(None)))).scalar_one()
    exams = (await session.execute(
        select(func.count(func.distinct(PaperListing.exam_id))).select_from(PaperListing).join(Exam, PaperListing.exam_id == Exam.id).where(Exam.kind != "university_site")
    )).scalar_one()
    return {
        "papers_total": await one([]),
        "university_papers": university,
        "exam_papers": await exam_kind("exam"),
        "board_papers": await exam_kind("board"),
        "courses": courses,
        "exams": exams,
    }
