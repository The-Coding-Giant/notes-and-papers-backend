"""SEO bookkeeping for the admin panel: page issues from our own data, Search Console metrics,
and the health checks (stored-PDF link check, storage usage)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import (
    Course,
    Exam,
    File,
    Paper,
    RightsStatus,
    SeoPage,
    Subject,
    Term,
    University,
)
from app.services.queries import visible_papers
from app.services.storage import Storage, get_storage

log = logging.getLogger(__name__)
BATCH = 1000
# A paper page is built from its title, description, details, FAQs and related papers (300+ words), not from the text inside the PDF
# (scanned papers have none). So a page is thin only when its own description is missing or tiny.
THIN_DESCRIPTION_CHARS = 80
# Pages for these kinds are not dated papers; a missing year is not a defect for them.
YEARLESS_KINDS = {"syllabus", "notes", "mock_test"}
# A subject page that lists a single paper only repeats that paper's page, so the site marks it noindex and leaves it out of the sitemap.
MIN_PAPERS_FOR_SUBJECT_PAGE = 2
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
        select(Paper.slug, Paper.meta_title, Paper.meta_description, Paper.file_id, Paper.year, Paper.rights_status, Paper.course_id, Exam.slug, Paper.kind)
        .outerjoin(Exam, Paper.exam_id == Exam.id)
        .where(visible_papers())
    )
    for slug, mt, md, file_id, year, rights, course_id, exam_slug, kind in papers:
        link_only = rights == RightsStatus.link_only
        issues = []
        if not mt:
            issues.append("missing_meta_title")
        if not md:
            issues.append("missing_meta_description")
        if md and len(md) < THIN_DESCRIPTION_CHARS:
            issues.append("thin_content")
        if file_id is None and not link_only:
            issues.append("no_stored_file")
        if year is None and kind not in YEARLESS_KINDS:
            issues.append("missing_year")
        path = f"/exams/{exam_slug}/{slug}" if course_id is None and exam_slug else f"/papers/{slug}"  # same rule as the website
        rows.append({"url": f"{base}{path}", "page_type": "paper", "issues": issues, "last_checked": now})

    subjects = await session.execute(
        select(University.slug, Course.slug, Term.slug, Subject.slug, func.count(Paper.id))
        .select_from(Paper).join(Subject, Paper.subject_id == Subject.id).join(Term, Subject.term_id == Term.id)
        .join(Course, Term.course_id == Course.id).join(University, Course.university_id == University.id)
        .where(visible_papers())
        .group_by(University.slug, Course.slug, Term.slug, Subject.slug)
    )
    single_paper_urls: list[str] = []
    for u, c, t, s, n in subjects:
        url = f"{base}/universities/{u}/{c}/{t}/{s}"
        if n < MIN_PAPERS_FOR_SUBJECT_PAGE:
            single_paper_urls.append(url)  # noindex on the site and not in the sitemap: nothing to report
            continue
        rows.append({"url": url, "page_type": "subject", "issues": [], "last_checked": now})
    courses = await session.execute(
        select(University.slug, Course.slug).join(Course, Course.university_id == University.id)
        .join(Paper, Paper.course_id == Course.id).where(visible_papers()).distinct()
    )
    for u, c in courses:
        rows.append({"url": f"{base}/universities/{u}/{c}", "page_type": "course", "issues": [], "last_checked": now})
    exams = await session.execute(
        select(Exam.slug).join(Paper, Paper.exam_id == Exam.id).where(visible_papers()).distinct()
    )
    for (e,) in exams:
        rows.append({"url": f"{base}/exams/{e}", "page_type": "exam", "issues": [], "last_checked": now})

    await _upsert_pages(session, rows)
    # Forget rows of single-paper subject pages recorded by earlier runs, and any flagged row this run did not check: its page
    # no longer exists (unpublished, renamed). Only rows with issues are removed, so Search Console data on other rows stays.
    for i in range(0, len(single_paper_urls), BATCH):
        await session.execute(delete(SeoPage).where(SeoPage.page_type == "subject", SeoPage.url.in_(single_paper_urls[i : i + BATCH])))
    await session.execute(delete(SeoPage).where(SeoPage.last_checked < now, func.cardinality(SeoPage.issues) > 0))
    await session.commit()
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


# Backblaze's free plan allows 2,500 "Class B" requests a day (every HEAD or download counts as one) and refuses everything
# once that is used up, which breaks PDF downloads for the rest of the day. Checking all 11,800 stored files in one run used
# the whole allowance several times over, so each run looks at a random sample instead (about 1 in 40 files per week).
LINK_CHECK_SAMPLE = 300
LINK_CHECK_MAX_ERRORS = 5  # storage refusing or failing: stop at once instead of hammering it


async def check_stored_files(session: AsyncSession, storage: Storage | None = None, limit: int = LINK_CHECK_SAMPLE) -> dict:
    """Weekly link check of our own PDFs: does a random sample of the stored files still exist in storage?"""
    storage = storage or get_storage()
    files = (await session.execute(select(File.id, File.r2_key).order_by(func.random()).limit(limit))).all()
    sem = asyncio.Semaphore(8)
    missing: list[str] = []
    errors = 0

    async def one(key: str) -> None:
        nonlocal errors
        async with sem:
            if errors >= LINK_CHECK_MAX_ERRORS:
                return
            try:
                if await asyncio.to_thread(storage.head, key) is None:
                    missing.append(key)
            except Exception as e:  # noqa: BLE001
                errors += 1
                log.warning("head %s failed: %s", key, e)

    await asyncio.gather(*(one(k) for _, k in files))
    used = (await session.execute(select(func.coalesce(func.sum(File.size_bytes), 0)))).scalar_one()
    return {"checked": len(files), "errors": errors, "missing": missing, "bytes_used": int(used),
            "storage_ratio": round(int(used) / STORAGE_FREE_TIER_BYTES, 3)}
