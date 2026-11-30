"""What the site really holds, as small fact sheets the language model writes from. The model never invents links or numbers:
every figure and every address comes from here, and the address is put into the message by code."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import Course, Exam, Paper, Term, University
from app.services.queries import visible_papers


@dataclass
class Target:
    kind: str  # "course" or "exam"
    name: str  # "BCA"  /  "UPSC Civil Services Examination (CSE)"
    holder: str  # the university, or "" for an exam
    url: str
    papers: int
    year_min: int | None
    year_max: int | None
    downloads: int
    parts: list[tuple[str, int]] = field(default_factory=list)  # ("Semester 1", 40) for a course

    @property
    def title(self) -> str:
        return f"{self.holder} {self.name}".strip() if self.holder else self.name


def _term_label(kind: str, number: int) -> str:
    return f"{kind.capitalize()} {number}"


async def course_targets(session: AsyncSession) -> list[Target]:
    base = get_settings().site_url
    rows = (await session.execute(
        select(University.name, University.slug, Course.id, Course.name, Course.slug,
               func.count(Paper.id), func.min(Paper.year), func.max(Paper.year), func.coalesce(func.sum(Paper.download_count), 0))
        .join(Course, Course.university_id == University.id).join(Paper, Paper.course_id == Course.id)
        .where(visible_papers()).group_by(University.name, University.slug, Course.id, Course.name, Course.slug)
    )).all()
    parts: dict = {}
    for cid, kind, number, n in (await session.execute(
        select(Course.id, Term.kind, Term.number, func.count(Paper.id))
        .join(Term, Term.course_id == Course.id).join(Paper, Paper.term_id == Term.id)
        .where(visible_papers()).group_by(Course.id, Term.kind, Term.number).order_by(Term.kind, Term.number)
    )).all():
        parts.setdefault(cid, []).append((_term_label(kind.value if hasattr(kind, "value") else str(kind), number), n))
    return [
        Target("course", cname, uname, f"{base}/universities/{uslug}/{cslug}", n, ymin, ymax, int(dl), parts.get(cid, []))
        for uname, uslug, cid, cname, cslug, n, ymin, ymax, dl in rows if n >= 8
    ]


async def exam_targets(session: AsyncSession) -> list[Target]:
    base = get_settings().site_url
    rows = (await session.execute(
        select(Exam.id, Exam.name, Exam.slug, func.count(Paper.id), func.min(Paper.year), func.max(Paper.year),
               func.coalesce(func.sum(Paper.download_count), 0))
        .join(Paper, Paper.exam_id == Exam.id).where(visible_papers()).group_by(Exam.id, Exam.name, Exam.slug)
    )).all()
    parts: dict = {}
    for eid, section, n in (await session.execute(
        select(Paper.exam_id, Paper.section, func.count(Paper.id))
        .where(visible_papers(), Paper.exam_id.isnot(None), Paper.section.isnot(None), Paper.section != "")
        .group_by(Paper.exam_id, Paper.section).order_by(Paper.exam_id, func.count(Paper.id).desc())
    )).all():
        parts.setdefault(eid, []).append((section, n))
    return [
        Target("exam", name, "", f"{base}/exams/{slug}", n, ymin, ymax, int(dl), parts.get(eid, []))
        for eid, name, slug, n, ymin, ymax, dl in rows if n >= 8
    ]
