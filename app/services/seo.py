"""SEO bookkeeping for the admin panel: page issues from our own data, Search Console metrics,
and the health checks (stored-PDF link check, storage usage)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import (
    Course,
    Exam,
    File,
    Paper,
    PaperStatus,
    RightsStatus,
    SeoPage,
    Subject,
    Term,
    University,
)
from app.services.storage import Storage, get_storage

log = logging.getLogger(__name__)
BATCH = 1000
THIN_TEXT_CHARS = 200
STORAGE_FREE_TIER_BYTES = 10 * 1024**3  # Backblaze B2 free tier: 10 GB


def _now() -> datetime:
    return datetime.now(UTC)


async def _upsert_pages(session: AsyncSession, rows: list[dict]) -> None:
    for i in range(0, len(rows), BATCH):
        stmt = insert(SeoPage).values(rows[i : i + BATCH])
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=["url"],
                set_={"page_type": stmt.excluded.page_type, "issues": stmt.excluded.issues, "last_checked": stmt.excluded.last_checked},
            )
        )
    await session.commit()


async def refresh_page_issues(session: AsyncSession) -> int:
    """Inspect every published paper/subject/course page for problems we can detect from the database."""
    base = get_settings().site_url
    now = _now()
    rows: list[dict] = []

    papers = await session.execute(
        select(Paper.slug, Paper.meta_title, Paper.meta_description, func.length(Paper.content_text), Paper.file_id, Paper.year, Paper.rights_status, Paper.course_id, Exam.slug)
        .outerjoin(Exam, Paper.exam_id == Exam.id)
        .where(Paper.status == PaperStatus.published)
    )
    for slug, mt, md, text_len, file_id, year, rights, course_id, exam_slug in papers:
        link_only = rights == RightsStatus.link_only
        issues = []
        if not mt:
            issues.append("missing_meta_title")
        if not md:
            issues.append("missing_meta_description")
        # Link-only pages carry metadata, not file text, by design: that is not a defect.
        if (text_len or 0) < THIN_TEXT_CHARS and not link_only:
            issues.append("thin_content")
        if file_id is None and not link_only:
            issues.append("no_stored_file")
        if year is None:
            issues.append("missing_year")
        path = f"/exams/{exam_slug}/{slug}" if course_id is None and exam_slug else f"/papers/{slug}"  # same rule as the website
        rows.append({"url": f"{base}{path}", "page_type": "paper", "issues": issues, "last_checked": now})

    subjects = await session.execute(
        select(University.slug, Course.slug, Term.slug, Subject.slug, func.count(Paper.id))
        .select_from(Paper).join(Subject, Paper.subject_id == Subject.id).join(Term, Subject.term_id == Term.id)
        .join(Course, Term.course_id == Course.id).join(University, Course.university_id == University.id)
        .where(Paper.status == PaperStatus.published)
        .group_by(University.slug, Course.slug, Term.slug, Subject.slug)
    )
    for u, c, t, s, n in subjects:
        rows.append({
            "url": f"{base}/universities/{u}/{c}/{t}/{s}", "page_type": "subject",
            "issues": ["thin_content"] if n < 2 else [], "last_checked": now,
        })
    courses = await session.execute(
        select(University.slug, Course.slug).join(Course, Course.university_id == University.id)
        .join(Paper, Paper.course_id == Course.id).where(Paper.status == PaperStatus.published).distinct()
    )
    for u, c in courses:
        rows.append({"url": f"{base}/universities/{u}/{c}", "page_type": "course", "issues": [], "last_checked": now})
    exams = await session.execute(
        select(Exam.slug).join(Paper, Paper.exam_id == Exam.id).where(Paper.status == PaperStatus.published).distinct()
    )
    for (e,) in exams:
        rows.append({"url": f"{base}/exams/{e}", "page_type": "exam", "issues": [], "last_checked": now})

    await _upsert_pages(session, rows)
    return len(rows)


def _page_type(url: str) -> str:
    path = url.split("://", 1)[-1].split("/", 1)[-1]
    parts = [p for p in path.split("/") if p]
    if not parts:
        return "home"
    if parts[0] == "papers":
        return "paper"
    if parts[0] == "exams":
        return {1: "exams", 2: "exam", 3: "paper"}.get(len(parts), "other")
    if parts[0] == "universities":
        return {1: "universities", 2: "university", 3: "course", 4: "term", 5: "subject"}.get(len(parts), "other")
    return "other"


def _fetch_search_console(creds_json: str, site: str, start: date, end: date) -> list[dict]:
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_info(
        json.loads(creds_json), scopes=["https://www.googleapis.com/auth/webmasters.readonly"]
    )
    session = AuthorizedSession(creds)
    endpoint = f"https://www.googleapis.com/webmasters/v3/sites/{quote(site, safe='')}/searchAnalytics/query"
    out: list[dict] = []
    start_row = 0
    while True:
        r = session.post(endpoint, json={
            "startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["page"],
            "rowLimit": 25000, "startRow": start_row,
        }, timeout=60)
        r.raise_for_status()
        rows = r.json().get("rows", [])
        out += rows
        if len(rows) < 25000:
            return out
        start_row += 25000


async def sync_search_console(session: AsyncSession, days: int = 28) -> dict:
    s = get_settings()
    if not (s.google_sc_credentials_json and s.google_sc_site_url):
        return {"skipped": "GOOGLE_SC_CREDENTIALS_JSON / GOOGLE_SC_SITE_URL not configured"}
    end = date.today() - timedelta(days=3)  # Search Console data lags by ~2-3 days
    rows = await asyncio.to_thread(_fetch_search_console, s.google_sc_credentials_json, s.google_sc_site_url, end - timedelta(days=days), end)
    now = _now()
    values = [
        {
            "url": r["keys"][0], "page_type": _page_type(r["keys"][0]), "clicks": int(r["clicks"]),
            "impressions": int(r["impressions"]), "ctr": r["ctr"], "position": r["position"],
            # Having impressions means Google serves the page, so it is indexed. The inverse is not provable here.
            "indexed": True if r["impressions"] > 0 else None, "last_checked": now,
        }
        for r in rows
    ]
    for i in range(0, len(values), BATCH):
        stmt = insert(SeoPage).values(values[i : i + BATCH])
        await session.execute(stmt.on_conflict_do_update(
            index_elements=["url"],
            set_={c: getattr(stmt.excluded, c) for c in ("clicks", "impressions", "ctr", "position", "last_checked")}
            | {"indexed": func.coalesce(stmt.excluded.indexed, SeoPage.indexed)},
        ))
    await session.commit()
    return {"pages": len(values)}


async def check_stored_files(session: AsyncSession, storage: Storage | None = None, limit: int = 20000) -> dict:
    """Weekly link check of our own PDFs: does every stored file still exist in storage?"""
    storage = storage or get_storage()
    files = (await session.execute(select(File.id, File.r2_key).limit(limit))).all()
    sem = asyncio.Semaphore(8)
    missing: list[str] = []

    async def one(key: str) -> None:
        async with sem:
            try:
                if await asyncio.to_thread(storage.head, key) is None:
                    missing.append(key)
            except Exception as e:  # noqa: BLE001
                log.warning("head %s failed: %s", key, e)

    await asyncio.gather(*(one(k) for _, k in files))
    used = (await session.execute(select(func.coalesce(func.sum(File.size_bytes), 0)))).scalar_one()
    return {"checked": len(files), "missing": missing, "bytes_used": int(used),
            "storage_ratio": round(int(used) / STORAGE_FREE_TIER_BYTES, 3)}
