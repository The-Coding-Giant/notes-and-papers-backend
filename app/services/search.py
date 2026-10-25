"""Search. Postgres full-text (`tsvector`) plus `pg_trgm` for typo tolerance.

`SearchBackend` is the interface Typesense/Meilisearch can implement later (docs/projectflow.md section 3).
Query handling is deliberately forgiving: "BCA 1st year question papers Rajasthan University" becomes
{course/title token "bca", term filter year 1}; filler words are dropped, every other word must match.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Course, Exam, Paper, Subject, Term, TermKind, University
from app.schemas.public import FacetBucket, Facets, PaperSummary
from app.services.queries import published_papers, to_summary

STOP_WORDS = {
    "question", "questions", "paper", "papers", "previous", "year", "years", "pyq", "pdf", "download", "free",
    "rajasthan", "university", "uniraj", "ru", "of", "the", "for", "and", "in", "to", "a", "old", "exam",
    "examination", "sample", "model", "solved", "notes", "syllabus",
}
_ORD = {"1st": 1, "first": 1, "2nd": 2, "second": 2, "3rd": 3, "third": 3, "4th": 4, "fourth": 4}
_YEAR = re.compile(r"^(19|20)\d{2}$")


@dataclass
class ParsedQuery:
    raw: str
    terms: list[str] = field(default_factory=list)
    year: int | None = None
    # "1st year" -> academic year; "part 2" / "sem 3" are exact term filters
    academic_year: int | None = None
    part: int | None = None
    semester: int | None = None


def parse_query(q: str) -> ParsedQuery:
    pq = ParsedQuery(raw=q.strip())
    tokens = re.findall(r"[a-z0-9]+", q.lower())
    i = 0
    while i < len(tokens):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if nxt == "year" and (t in _ORD or re.fullmatch(r"[1-9](st|nd|rd|th)", t)):
            pq.academic_year = _ORD.get(t) or int(t[0])
            i += 2
            continue
        if t in ("part", "sem", "semester") and nxt and nxt.isdigit() and 1 <= int(nxt) <= 12:
            if t == "part":
                pq.part = int(nxt)
            else:
                pq.semester = int(nxt)
            i += 2
            continue
        if _YEAR.match(t):
            pq.year = int(t)
        elif t not in STOP_WORDS and len(t) > 1:
            pq.terms.append(t)
        i += 1
    return pq


@dataclass
class SearchFilters:
    q: str = ""
    course: str | None = None
    exam: str | None = None
    term: str | None = None
    subject: str | None = None
    year: int | None = None
    kind: str | None = None
    sort: str = "relevance"  # relevance | latest | year | popular


class SearchBackend(Protocol):
    async def search(
        self, session: AsyncSession, f: SearchFilters, page: int, size: int, *, with_facets: bool = True
    ) -> tuple[list[PaperSummary], int, Facets | None]: ...

    async def suggest(self, session: AsyncSession, q: str, limit: int = 6) -> list[str]: ...


def _term_clause(token: str):
    tsq = func.to_tsquery("simple", f"{token}:*")
    parts = [
        Paper.search_vector.op("@@")(tsq),
        Course.name.ilike(f"%{token}%"),
        Subject.name.ilike(f"%{token}%"),
        Exam.name.ilike(f"%{token}%"),
        Paper.section.ilike(f"%{token}%"),
        Course.aliases.any(token),
    ]
    if len(token) >= 5:  # typo tolerance only for words long enough to avoid noise
        parts.append(func.word_similarity(token, Paper.title) > 0.4)
    return or_(*parts)


def _short(name: str) -> str:
    """"Rajasthan Technical University (RTU)" -> "RTU", "Rajasthan University" -> "RU"."""
    return "".join(w[0] for w in name.split() if w[0].isupper()) or name


class PostgresSearch:
    def _conditions(self, f: SearchFilters) -> tuple[list, ParsedQuery]:
        pq = parse_query(f.q)
        where: list = []
        for t in pq.terms:
            where.append(_term_clause(t))
        year = f.year or pq.year
        if year:
            where.append(Paper.year == year)
        if pq.academic_year:
            n = pq.academic_year
            where.append(
                or_(
                    and_(Term.kind == TermKind.part, Term.number == n),
                    and_(Term.kind == TermKind.semester, Term.number.in_([2 * n - 1, 2 * n])),
                )
            )
        if pq.part:
            where.append(and_(Term.kind == TermKind.part, Term.number == pq.part))
        if pq.semester:
            where.append(and_(Term.kind == TermKind.semester, Term.number == pq.semester))
        if f.course:
            if "/" in f.course:  # "university-slug/course-slug": the same course slug exists at several universities
                uni_slug, course_slug = f.course.split("/", 1)
                where.append(University.slug == uni_slug)
                where.append(Course.slug == course_slug)
            else:
                where.append(Course.slug == f.course)
        if f.exam:
            where.append(Exam.slug == f.exam)
        if f.term:
            where.append(Term.slug == f.term)
        if f.subject:
            where.append(Subject.slug == f.subject)
        if f.kind:
            where.append(Paper.kind == f.kind)
        return where, pq

    async def search(self, session: AsyncSession, f: SearchFilters, page: int, size: int, *, with_facets: bool = True):
        where, pq = self._conditions(f)
        base: Select = published_papers().where(*where)

        total = (await session.execute(select(func.count()).select_from(base.order_by(None).subquery()))).scalar_one()

        clean = " ".join(pq.terms)
        latest = func.coalesce(Paper.branded_at, Paper.published_at, Paper.created_at).desc().nulls_last()
        if f.sort == "popular":
            order = [Paper.download_count.desc(), latest, Paper.id.desc()]
        elif f.sort == "year":
            order = [Paper.year.desc().nulls_last(), latest, Paper.title, Paper.id.desc()]
        elif f.sort == "latest" or not clean:
            order = [latest, Paper.id.desc()]
        else:
            order = [func.similarity(Paper.title, clean).desc(), Paper.year.desc().nulls_last(), latest, Paper.id.desc()]
        rows = (await session.execute(base.order_by(*order).limit(size).offset((page - 1) * size))).all()

        facets = await self._facets(session, where) if with_facets else None
        return [to_summary(r) for r in rows], total, facets

    async def _facets(self, session: AsyncSession, where: list) -> Facets:
        def grouped(*cols):
            return published_papers(*cols, func.count().label("n")).where(*where).group_by(*cols)

        courses = (await session.execute(grouped(University.slug, Course.slug, Course.name, University.name).where(Course.slug.is_not(None)).order_by(func.count().desc()))).all()
        years = (await session.execute(grouped(Paper.year).where(Paper.year.is_not(None)).order_by(Paper.year.desc()))).all()
        exams = (await session.execute(grouped(Exam.slug, Exam.name).where(Exam.slug.is_not(None)).order_by(func.count().desc()).limit(30))).all()
        kinds = (await session.execute(grouped(Paper.kind).order_by(func.count().desc()))).all()
        return Facets(
            courses=[FacetBucket(value=f"{r[0]}/{r[1]}", label=f"{r[2]} ({_short(r[3])})", count=r[4]) for r in courses],
            exams=[FacetBucket(value=r[0], label=r[1], count=r[2]) for r in exams],
            years=[FacetBucket(value=str(r[0]), label=str(r[0]), count=r[1]) for r in years],
            kinds=[FacetBucket(value=r[0], label=r[0].replace("_", " ").title(), count=r[1]) for r in kinds],
        )

    async def suggest(self, session: AsyncSession, q: str, limit: int = 6) -> list[str]:
        q = " ".join(re.findall(r"[a-z0-9]+", q.lower()))
        if len(q) < 2:
            return []
        sim = func.greatest(
            func.word_similarity(q, Subject.name),
            func.word_similarity(q, Course.name),
        )
        stmt = (
            select(Subject.name, Course.name, Term.kind, Term.number, sim.label("sim"))
            .select_from(Subject)
            .join(Term, Subject.term_id == Term.id)
            .join(Course, Term.course_id == Course.id)
            .where(or_(Subject.name.ilike(f"%{q}%"), Course.name.ilike(f"{q}%"), sim > 0.45))
            .where(select(Paper.id).where(Paper.subject_id == Subject.id, Paper.status == "published").exists())
            .order_by(sim.desc(), Subject.name)
            .limit(limit * 3)
        )
        out: list[str] = []
        for subject, course, kind, number, _ in (await session.execute(stmt)).all():
            kind_s = kind.value if hasattr(kind, "value") else kind
            text = f"{subject} {course} {'Part' if kind_s == 'part' else 'Semester'} {number}"
            if text not in out:
                out.append(text)
            if len(out) >= limit:
                break
        if len(out) < limit:
            exams = (await session.execute(select(Exam.name).where(Exam.name.ilike(f"%{q}%")).order_by(Exam.name).limit(limit))).scalars()
            out += [n for n in exams if n not in out][: limit - len(out)]
        return out


_backend: SearchBackend = PostgresSearch()


def get_search_backend() -> SearchBackend:
    return _backend
