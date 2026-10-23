"""Idempotent seed: Rajasthan University, common courses with their terms, default sources and settings.

Course schemes and term counts are sensible defaults, editable by an admin later (docs/DECISIONS.md D-4).
Existing rows are never overwritten.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import Course, RightsStatus, SchemeKind, Setting, Source, Term, TermKind, University

UNIVERSITY = {
    "slug": "rajasthan-university",
    "name": "Rajasthan University",
    "website": "https://uniraj.ac.in/",
    "description": None,
}


@dataclass(frozen=True)
class CourseSeed:
    slug: str
    name: str
    level: str
    scheme: SchemeKind
    terms: int
    aliases: tuple[str, ...] = ()


A, S = SchemeKind.annual, SchemeKind.semester
COURSES: list[CourseSeed] = []  # courses come from the imported data

SOURCES = [
    # name, adapter, base_url, enabled, rights, respect_robots, config
    ("Rajasthan University (official)", "uniraj", "https://uniraj.ac.in/", False, RightsStatus.unknown, True,
     {"note": "Enable after inspecting the official papers pages and setting selectors in config."}),
    ("User uploads", "uploads", "", True, RightsStatus.unknown, True, {}),
    # Rule 2.1: never enabled by default, and link_only so no file is copied until an admin records permission.
    ("UOR Online", "uoronline", "https://www.uoronline.com/", False, RightsStatus.link_only, True, {}),
    ("RTU Online", "rtuonline", "https://www.rtuonline.com/", False, RightsStatus.link_only, True, {}),
    ("PYQ Online", "pyqonline", "https://www.pyqonline.com/", False, RightsStatus.link_only, True, {}),
]

DEFAULT_SETTINGS = {
    "auto_publish_confidence": 0.8,
    "alert_recipients": [],
    "feature_flags": {"uploads": True, "signups": True},
    "rate_limits": {"search_per_min": 60, "report_per_hour": 5, "download_per_min": 30},
    "anomaly_drop_ratio": 0.5,
}


async def seed(session: AsyncSession) -> dict[str, int]:
    created = {"university": 0, "courses": 0, "terms": 0, "sources": 0, "settings": 0}

    uni = (await session.execute(select(University).where(University.slug == UNIVERSITY["slug"]))).scalar_one_or_none()
    if uni is None:
        uni = University(**UNIVERSITY)
        session.add(uni)
        await session.flush()
        created["university"] = 1

    for cs in COURSES:
        course = (
            await session.execute(select(Course).where(Course.university_id == uni.id, Course.slug == cs.slug))
        ).scalar_one_or_none()
        if course is None:
            course = Course(
                university_id=uni.id, name=cs.name, slug=cs.slug, level=cs.level, scheme=cs.scheme,
                aliases=list(cs.aliases),
            )
            session.add(course)
            await session.flush()
            created["courses"] += 1
        kind = TermKind.part if cs.scheme == SchemeKind.annual else TermKind.semester
        for n in range(1, cs.terms + 1):
            slug = f"{kind.value}-{n}"
            stmt = (
                insert(Term)
                .values(course_id=course.id, kind=kind, number=n, slug=slug)
                .on_conflict_do_nothing(index_elements=["course_id", "slug"])
            )
            res = await session.execute(stmt)
            created["terms"] += res.rowcount or 0

    existing = {s.adapter for s in (await session.execute(select(Source))).scalars()}
    for name, adapter, base_url, enabled, rights, robots, config in SOURCES:
        if adapter in existing:
            continue
        session.add(
            Source(
                name=name, adapter=adapter, base_url=base_url or get_settings().site_url, enabled=enabled,
                rights_status=rights, respect_robots=robots, config=config,
            )
        )
        created["sources"] += 1

    for key, value in DEFAULT_SETTINGS.items():
        res = await session.execute(
            insert(Setting).values(key=key, value=value).on_conflict_do_nothing(index_elements=["key"])
        )
        created["settings"] += res.rowcount or 0

    await session.commit()
    return created
