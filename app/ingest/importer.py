"""Loads data/scraped/<site>/ into Postgres. Idempotent: re-running updates rows in place and never deletes.

Mapping (docs/DECISIONS.md D-20):
- uoronline  -> Rajasthan University > courses > terms > subjects; every placement becomes a paper_listings row.
- pyqonline  -> exams (kind exam | board | university_site); sections are stored on paper_listings.
- Papers keep ``original_pdf_url`` (the source site's own PDF; downloads redirect there, no file is stored).
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Course,
    Exam,
    Paper,
    PaperListing,
    PaperStatus,
    RightsStatus,
    SchemeKind,
    Source,
    Subject,
    Term,
    TermKind,
    University,
)
from app.ingest.seo_meta import fill_seo_meta
from app.scrape.metadata import recover_metadata
from app.scrape.output import read_site
from app.scrape.text import slugify, smart_title

log = logging.getLogger(__name__)
# Course-style sites: which university each one belongs to (slug, name, website).
UNIVERSITIES = {
    "uoronline": ("rajasthan-university", "Rajasthan University", "https://uniraj.ac.in/"),
    "rtuonline": ("rajasthan-technical-university", "Rajasthan Technical University (RTU)", "https://rtu.ac.in/"),
}
PERMISSION = "Owned by the project owner; PDFs are linked, not copied."
PERMISSION_NOTES = {
    "rtuonline": (
        "Confirmed by the project owner (2026-10-22) as one of their own three sites (uoronline, rtuonline, pyqonline). Its robots.txt disallows "
        "generic crawlers, so it is read only by the owner's own tool with respect_robots=false. PDFs are linked, not copied."
    ),
}
CHUNK = 500
EXAM_KINDS = {"exam": "exam", "board": "board", "university": "university_site"}


def _level(name: str) -> str:
    return "PG" if name.upper().replace(".", "").startswith(("M", "PHD")) and name.upper() not in ("MBBS",) else "UG"


def _clean_name(name: str) -> str:
    """Exam names sometimes carry a Hindi duplicate whose marks were lost; keep the readable Latin part."""
    name = name.replace("\u2019", "'").replace("\u2018", "'")
    name = "".join(ch if ord(ch) < 128 else " " for ch in name)
    name = re.sub(r"\(\s*\)", " ", name)  # parentheses that only held Hindi text
    return re.sub(r"\s+", " ", name).strip(" -") or name


def _term_slug(kind: str, number: int) -> str:
    return f"{kind}-{number}"


async def _source(s: AsyncSession, site: str) -> Source:
    src = (await s.execute(select(Source).where(Source.adapter == site))).scalars().first()
    if src is None:
        src = Source(name=site, adapter=site, base_url=f"https://www.{site}.com/")
        s.add(src)
    src.rights_status = RightsStatus.link_only
    src.respect_robots = False
    src.permission_note = PERMISSION_NOTES.get(site, PERMISSION)
    src.last_run_at = datetime.now(UTC)
    await s.flush()
    return src


async def _university(s: AsyncSession, site: str) -> University:
    slug, name, website = UNIVERSITIES[site]
    uni = (await s.execute(select(University).where(University.slug == slug))).scalar_one_or_none()
    if uni is None:
        uni = University(slug=slug, name=name, website=website)
        s.add(uni)
        await s.flush()
    return uni


async def _upsert_papers(s: AsyncSession, src: Source, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Bulk upsert on (source_id, source_url); returns {source_url: paper_id}."""
    ids: dict[str, Any] = {}
    taken = {r[0] for r in (await s.execute(select(Paper.slug))).all()}
    now = datetime.now(UTC)
    for r in rows:
        r["source_id"] = src.id
        r["status"] = PaperStatus.published
        r["rights_status"] = RightsStatus.link_only
        r["published_at"] = now
    for i in range(0, len(rows), CHUNK):
        chunk = rows[i : i + CHUNK]
        have = {
            u: (pid, slug)
            for u, pid, slug in (
                await s.execute(
                    select(Paper.source_url, Paper.id, Paper.slug).where(
                        Paper.source_id == src.id, Paper.source_url.in_([c["source_url"] for c in chunk])
                    )
                )
            ).all()
        }
        for c in chunk:
            if c["source_url"] in have:
                c["slug"] = have[c["source_url"]][1]  # slugs are stable once public
            else:
                base, n = c["slug"], 2
                while c["slug"] in taken:
                    c["slug"] = f"{base}-{n}"
                    n += 1
                taken.add(c["slug"])
        stmt = insert(Paper).values(chunk)
        update_cols = {
            k: getattr(stmt.excluded, k)
            for k in chunk[0]
            if k not in ("source_id", "source_url", "slug", "status", "published_at")
        }
        stmt = stmt.on_conflict_do_update(index_elements=["source_id", "source_url"], set_=update_cols).returning(
            Paper.source_url, Paper.id
        )
        for url, pid in (await s.execute(stmt)).all():
            ids[url] = pid
    return ids


GENERIC_TITLES = {"answer key", "download pdf", "pdf", "solution", "solutions", "syllabus", "question paper", "paper"}


def _better_title(r: dict[str, Any]) -> str:
    """Exam and board papers: 'Answer Key' alone is useless in search results. Build the title from the file name
    ('gate-2010-mn-question-paper-set-1-answer' -> 'GATE 2010 MN Question Paper Set 1 Answer'), or add the exam name to
    a bare syllabus title ('Maithili (18)' -> 'Maithili (18) Syllabus - UGC-NET')."""
    title = r["title"]
    place = (r.get("placements") or [{}])[0]
    if place.get("entity_type") not in ("exam", "board"):
        return title
    exam = place.get("entity_name") or ""
    if title.strip().lower() in GENERIC_TITLES:
        built = smart_title(slugify(r["slug"]).split("-"))
        return built if built and len(built.split()) >= 3 else f"{title} - {exam}".strip(" -")
    if r.get("kind") == "syllabus" and exam and exam.lower() not in title.lower() and "syllabus" not in title.lower():
        return f"{title} Syllabus - {exam}"
    return title


def _paper_row(r: dict[str, Any]) -> dict[str, Any]:
    recovered = recover_metadata(r["slug"], r["title"], r["kind"])
    exam_date = None
    if r.get("exam_date"):
        try:
            exam_date = date.fromisoformat(r["exam_date"])
        except ValueError:
            exam_date = None
    return {
        "source_url": r["page_url"] or r["pdf_url"],
        "original_pdf_url": r["pdf_url"],
        "title": _better_title(r),
        "slug": r["slug"],
        "year": r["year"] or recovered.get("year"),
        "session": r["session"],
        "paper_code": r["paper_code"],
        "kind": recovered.get("kind", r["kind"]),
        "language": r["language"],
        "exam_date": exam_date or recovered.get("exam_date"),
        "tags": r["tags"],
        "source_hash": None,
        "missing_from_source": False,
    }


async def import_courses_site(s: AsyncSession, site: str, entities: list[dict], resources: list[dict]) -> dict[str, int]:
    uni = await _university(s, site)
    src = await _source(s, site)

    courses: dict[str, Course] = {}
    existing = {c.slug: c for c in (await s.execute(select(Course).where(Course.university_id == uni.id))).scalars()}
    schemes: dict[str, set[str]] = {}
    for r in resources:
        for p in r["placements"]:
            if p["term_kind"]:
                schemes.setdefault(p["entity_slug"], set()).add(p["term_kind"])
    for e in entities:
        c = existing.get(e["slug"])
        kinds = schemes.get(e["slug"], set())
        scheme = SchemeKind.semester if "semester" in kinds else SchemeKind.annual
        if c is None:
            c = Course(university_id=uni.id, slug=e["slug"], name=e["name"], level=_level(e["name"]), scheme=scheme)
            s.add(c)
        else:
            c.name, c.scheme = e["name"], scheme
        courses[e["slug"]] = c
    await s.flush()

    # terms
    term_keys = {(p["entity_slug"], p["term_kind"], p["term_number"]) for r in resources for p in r["placements"] if p["term_kind"]}
    terms: dict[tuple, Term] = {
        (c.slug, t.kind.value, t.number): t
        for t, c in (
            await s.execute(select(Term, Course).join(Course, Term.course_id == Course.id).where(Course.university_id == uni.id))
        ).all()
    }
    for key in sorted(term_keys):
        if key not in terms:
            slug, kind, number = key
            t = Term(course_id=courses[slug].id, kind=TermKind(kind), number=number, slug=_term_slug(kind, number))
            s.add(t)
            terms[key] = t
    await s.flush()

    # subjects (per term)
    subjects: dict[tuple, Subject] = {}
    for t, sub in (await s.execute(select(Term, Subject).join(Subject, Subject.term_id == Term.id))).all():
        subjects[(t.id, sub.slug)] = sub
    listings_plan: list[tuple[str, dict]] = []
    for r in resources:
        for p in r["placements"]:
            term = terms.get((p["entity_slug"], p["term_kind"], p["term_number"])) if p["term_kind"] else None
            subj = None
            if term is not None and r["subject"]:
                sslug = slugify(r["subject"])
                subj = subjects.get((term.id, sslug))
                if subj is None:
                    subj = Subject(term_id=term.id, name=r["subject"], slug=sslug, paper_code=r["paper_code"])
                    s.add(subj)
                    subjects[(term.id, sslug)] = subj
            listings_plan.append((r["source_key"], {"course": courses[p["entity_slug"]], "term": term, "subject": subj, "p": p}))
    await s.flush()

    by_key = {r["source_key"]: r for r in resources}
    rows = []
    first: dict[str, dict] = {}
    for key, item in listings_plan:
        first.setdefault(key, item)
    for key, r in by_key.items():
        row = _paper_row(r)
        item = first.get(key)
        if item:
            row.update(course_id=item["course"].id, term_id=item["term"].id if item["term"] else None,
                       subject_id=item["subject"].id if item["subject"] else None, section=item["p"]["section"])
        rows.append(row)
    ids = await _upsert_papers(s, src, rows)

    await _write_listings(s, {ids[(by_key[k]["page_url"] or by_key[k]["pdf_url"])] for k in by_key}, [
        {"paper_id": ids[by_key[k]["page_url"] or by_key[k]["pdf_url"]], "course_id": it["course"].id,
         "term_id": it["term"].id if it["term"] else None, "subject_id": it["subject"].id if it["subject"] else None,
         "section": it["p"]["section"], "position": it["p"]["position"]}
        for k, it in listings_plan
    ])
    return {"courses": len(courses), "terms": len(terms), "subjects": len(subjects), "papers": len(ids), "listings": len(listings_plan)}


async def _write_listings(s: AsyncSession, paper_ids: set, rows: list[dict]) -> None:
    ids = list(paper_ids)
    for i in range(0, len(ids), 2000):
        await s.execute(text("delete from paper_listings where paper_id = any(:ids)"), {"ids": ids[i : i + 2000]})
    for i in range(0, len(rows), CHUNK):
        chunk = rows[i : i + CHUNK]
        await s.execute(insert(PaperListing).values(chunk).on_conflict_do_nothing())


async def import_pyqonline(s: AsyncSession, entities: list[dict], resources: list[dict]) -> dict[str, int]:
    src = await _source(s, "pyqonline")
    existing = {e.slug: e for e in (await s.execute(select(Exam))).scalars()}
    exams: dict[tuple[str, str], Exam] = {}
    for e in entities:
        kind = EXAM_KINDS.get(e["type"], "exam")
        slug = e["slug"] if e["type"] != "university" else f"uni-{e['slug']}"
        ex = existing.get(slug)
        name = _clean_name(e.get("full_name") or e["name"])
        if ex is None:
            ex = Exam(slug=slug, name=name, kind=kind, source_url=e["url"])
            s.add(ex)
            existing[slug] = ex
        else:
            ex.name, ex.kind, ex.source_url = name, kind, e["url"]
        exams[(e["type"], e["slug"])] = ex
    await s.flush()

    def exam_for(p: dict) -> Exam:
        return exams[(p["entity_type"], p["entity_slug"])]

    by_key = {r["source_key"]: r for r in resources}
    rows = []
    for r in resources:
        row = _paper_row(r)
        p = r["placements"][0]
        row.update(exam_id=exam_for(p).id, section=p["section"])
        rows.append(row)
    ids = await _upsert_papers(s, src, rows)

    listings = []
    for r in by_key.values():
        pid = ids[r["page_url"] or r["pdf_url"]]
        seen = set()
        for p in r["placements"]:
            if (p["entity_slug"], p["section"]) in seen:
                continue
            seen.add((p["entity_slug"], p["section"]))
            listings.append({"paper_id": pid, "exam_id": exam_for(p).id, "section": p["section"], "position": p["position"]})
    await _write_listings(s, set(ids.values()), listings)
    return {"exams": len(exams), "papers": len(ids), "listings": len(listings)}


async def import_rajasthanboard(s: AsyncSession, entities: list[dict], resources: list[dict]) -> dict[str, int]:
    src = await _source(s, "rajasthanboard")
    ex = (await s.execute(select(Exam).where(Exam.slug == "uni-rajasthanboard"))).scalar_one_or_none()
    if ex is None:
        ex = Exam(
            slug="uni-rajasthanboard",
            name="RBSE (Rajasthan Board of Secondary Education)",
            kind="board",
            source_url="https://www.rajasthanboard.com/",
        )
        s.add(ex)
        await s.flush()
    else:
        ex.name = "RBSE (Rajasthan Board of Secondary Education)"
        ex.kind = "board"
        ex.source_url = "https://www.rajasthanboard.com/"

    by_key = {r["source_key"]: r for r in resources}
    rows = []
    for r in resources:
        row = _paper_row(r)
        p = r["placements"][0]
        row.update(exam_id=ex.id, section=p["section"])
        rows.append(row)
    ids = await _upsert_papers(s, src, rows)

    listings = []
    for r in by_key.values():
        pid = ids[r["page_url"] or r["pdf_url"]]
        seen = set()
        for p in r["placements"]:
            if (p["entity_slug"], p["section"]) in seen:
                continue
            seen.add((p["entity_slug"], p["section"]))
            listings.append({"paper_id": pid, "exam_id": ex.id, "section": p["section"], "position": p["position"]})
    await _write_listings(s, set(ids.values()), listings)
    return {"exams": 1, "papers": len(ids), "listings": len(listings)}


async def import_site(s: AsyncSession, site: str) -> dict[str, int]:
    entities, resources = read_site(site)
    if site in UNIVERSITIES:
        stats = await import_courses_site(s, site, entities, resources)
    elif site == "rajasthanboard":
        stats = await import_rajasthanboard(s, entities, resources)
    else:
        stats = await import_pyqonline(s, entities, resources)
    await s.commit()
    stats["seo_meta"] = await fill_seo_meta(s)  # titles, descriptions and keywords for papers that have none
    log.info("imported %s: %s", site, stats)
    return stats
