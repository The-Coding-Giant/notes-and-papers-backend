"""Search. Postgres full-text (`tsvector`) plus `pg_trgm` for typo tolerance.

`SearchBackend` is the interface Typesense/Meilisearch can implement later (docs/projectflow.md section 3).
Query handling is deliberately forgiving: "BCA 1st year question papers Rajasthan University" becomes
{course/title token "bca", term filter year 1}; filler words are dropped, every other word must match.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import and_, func, literal_column, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Course, Exam, Paper, PaperStatus, Subject, Term, TermKind, University
from app.schemas.public import FacetBucket, Facets, PaperSummary
from app.services.queries import SUMMARY_COLUMNS, published_papers, thumbnail_url, visible_papers

STOP_WORDS = {
    "question", "questions", "paper", "papers", "previous", "year", "years", "pyq", "pdf", "download", "free",
    "rajasthan", "university", "uniraj", "ru", "of", "the", "for", "and", "in", "to", "a", "old", "exam",
    "examination", "sample", "model", "solved", "notes", "syllabus",
}
_ORD = {"1st": 1, "first": 1, "2nd": 2, "second": 2, "3rd": 3, "third": 3, "4th": 4, "fourth": 4}
_YEAR = re.compile(r"^(19|20)\d{2}$")
_TOKENS = re.compile(r"[^\W_\u0900-\u097f]+|[\u0900-\u097f]+")
_ALIASES = {
    "math": "mathematics", "maths": "mathematics", "ganit": "mathematics", "गणित": "mathematics",
    "कक्षा": "class", "आरबीएसई": "rbse", "सीबीएसई": "cbse",
    "विज्ञान": "science", "अंग्रेजी": "english", "अंग्रेज़ी": "english", "हिंदी": "hindi", "हिन्दी": "hindi",
    "प्रश्न": "question", "पत्र": "paper", "पेपर": "paper", "uspc": "upsc",
}
_TERM_WORDS = re.compile(r"\b(?:sem|semester|part|year)\s*\d+\b|\b\d(?:st|nd|rd|th)?\s+(?:sem|semester|year)\b|\b(?:1st|2nd|3rd|4th|first|second|third|fourth)\s+(?:sem|semester|year)\b", re.I)
_EXAMS = {"rbse": "uni-rajasthanboard", "cbse": "cbse", "upsc": "upsc"}

SEARCH_CACHE_TTL = 120.0
SEARCH_CACHE_MAX = 400
SUGGEST_CACHE_TTL = 600.0


@dataclass
class ParsedQuery:
    raw: str
    terms: list[str] = field(default_factory=list)
    year: int | None = None
    # "1st year" -> academic year; "part 2" / "sem 3" are exact term filters
    academic_year: int | None = None
    part: int | None = None
    semester: int | None = None
    school_class: int | None = None
    exam: str | None = None


def parse_query(q: str) -> ParsedQuery:
    pq = ParsedQuery(raw=q.strip())
    normalized = unicodedata.normalize("NFKC", q).lower()
    normalized = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in normalized)
    tokens = [_ALIASES.get(t, t) for t in _TOKENS.findall(normalized)]
    i = 0
    while i < len(tokens):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        grade = re.fullmatch(r"(1[0-2]|[1-9])(?:st|nd|rd|th)?", nxt or "")
        if t == "class" and grade:
            pq.school_class = int(grade[1])
            i += 2
            continue
        if t in _EXAMS and (pq.exam is None or pq.exam == _EXAMS[t]):
            pq.exam = _EXAMS[t]
            i += 1
            continue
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
        elif t not in STOP_WORDS and (len(t) > 1 or (t == "c" and "programming" in tokens)):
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


def _typo_pattern(token: str) -> str | None:
    """Match a whole word with an inserted, missing, replaced, or swapped letter."""
    if not token.isascii() or not token.isalpha() or not 3 <= len(token) <= 24:
        return None
    variants = []
    for i in range(len(token)):
        before, after = token[:i], token[i + 1 :]
        variants.append(f"{before}[a-z]{after}")
        variants.append(f"{before}[a-z]{token[i:]}")
        if len(token) > 3:
            variants.append(before + after)
        if after:
            variants.append(before + after[0] + token[i] + after[1:])
    variants.append(f"{token}[a-z]")
    return rf"(^|[^a-z0-9])(?:{'|'.join(variants)})($|[^a-z0-9])"


def _term_clause(token: str, *, fuzzy: bool = False):
    tsq = func.to_tsquery("simple", f"{token}:*") if token.isascii() and len(token) > 1 else func.plainto_tsquery("simple", token)
    published = visible_papers()
    pattern = _typo_pattern(token) if fuzzy else None

    def matches(column):
        if token == "c":
            return column.regexp_match(r"(^|[^a-z0-9])c($|[^a-z0-9])", flags="i")
        if token == "mathematics":
            return or_(column.ilike("%mathematics%"), column.regexp_match(r"(^|[^a-z0-9])maths?($|[^a-z0-9])", flags="i"))
        exact = column.ilike(f"%{token}%")
        return or_(exact, column.regexp_match(pattern, flags="i")) if pattern else exact

    # Combining FTS + joined ILIKEs with top-level OR defeats GIN indexes and forces a TOAST seq scan across papers.
    # Unioning indexed Paper.id subqueries lets Postgres use papers_fts, subjects_name_trgm, and papers_section_trgm.
    branches = [
        select(Paper.id).where(published, Paper.search_vector.op("@@")(tsq)),
        select(Paper.id)
        .select_from(Paper)
        .join(Course, Paper.course_id == Course.id)
        .where(published, or_(matches(Course.name), Course.aliases.any(token))),
        select(Paper.id)
        .select_from(Paper)
        .join(Subject, Paper.subject_id == Subject.id)
        .where(published, matches(Subject.name)),
        select(Paper.id)
        .select_from(Paper)
        .join(Exam, Paper.exam_id == Exam.id)
        .where(published, matches(Exam.name)),
        select(Paper.id).where(published, matches(Paper.section)),
    ]
    title_matches = []
    if token in {"mathematics", "c"}:
        title_matches.append(matches(Paper.title))
    elif pattern:
        title_matches.append(Paper.title.regexp_match(pattern, flags="i"))
    if fuzzy and len(token) >= 5 and token.isascii() and token != "mathematics":
        title_matches.append(func.word_similarity(token, Paper.title) > 0.4)
    if title_matches:
        branches.append(select(Paper.id).where(published, or_(*title_matches)))
    return Paper.id.in_(union(*branches))


def _short(name: str) -> str:
    """"Rajasthan Technical University (RTU)" -> "RTU", "Rajasthan University" -> "RU"."""
    return "".join(w[0] for w in name.split() if w and w[0].isupper()) or name


def _decode_json_list(val: Any) -> list[dict[str, Any]]:
    if not val:
        return []
    if isinstance(val, str):
        parsed = json.loads(val)
        return parsed if isinstance(parsed, list) else []
    return list(val) if isinstance(val, list) else []


def _jsonb_agg_subq(subq, pairs: list[tuple[str, Any]]):
    args: list[Any] = []
    for key, col in pairs:
        args.append(key)
        args.append(col)
    return (
        select(func.coalesce(func.jsonb_agg(func.jsonb_build_object(*args)), literal_column("'[]'::jsonb")))
        .select_from(subq)
        .scalar_subquery()
    )


def _item_from_json(d: dict[str, Any]) -> PaperSummary:
    row = dict(d)
    key = row.pop("thumbnail_key", None)
    row["thumbnail_url"] = thumbnail_url(key)
    return PaperSummary.model_validate(row)


class PostgresSearch:
    def __init__(self) -> None:
        self._search_cache: OrderedDict[tuple, tuple[float, list[PaperSummary], int, Facets | None]] = OrderedDict()
        # Cached lightweight suggestion catalog: (expires_at, [(text, text_lower, subj_lower, course_lower)], [(exam_name, exam_lower)])
        self._suggest_data: tuple[float, list[tuple[str, str, str, str]], list[tuple[str, str]]] | None = None
        self._suggest_lock = asyncio.Lock()

    def clear_cache(self) -> None:
        self._search_cache.clear()
        self._suggest_data = None

    def _cache_key(self, f: SearchFilters, page: int, size: int, with_facets: bool) -> tuple:
        return (
            " ".join(f.q.lower().split()),
            f.course or "",
            f.exam or "",
            f.term or "",
            f.subject or "",
            f.year or 0,
            f.kind or "",
            f.sort,
            page,
            size,
            with_facets,
        )

    def _conditions(self, f: SearchFilters, *, fuzzy: bool = False) -> tuple[list, ParsedQuery]:
        pq = parse_query(f.q)
        where: list = []
        for t in pq.terms:
            where.append(_term_clause(t, fuzzy=fuzzy))
        if pq.exam:
            where.append(Exam.slug == pq.exam)
        if pq.school_class:
            grade = rf"(^|[^a-z0-9])class[ -]+0?{pq.school_class}(st|nd|rd|th)?($|[^a-z0-9])"
            where.append(or_(Paper.section.regexp_match(grade, flags="i"), Paper.title.regexp_match(grade, flags="i")))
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

    async def _run_cte_search(
        self,
        session: AsyncSession,
        f: SearchFilters,
        page: int,
        size: int,
        *,
        with_facets: bool,
        fuzzy: bool,
    ) -> tuple[list[PaperSummary], int, Facets | None]:
        where, pq = self._conditions(f, fuzzy=fuzzy)
        latest_expr = func.coalesce(Paper.branded_at, Paper.published_at, Paper.created_at)
        matched = (
            published_papers(
                *SUMMARY_COLUMNS,
                Paper.id.label("_paper_id"),
                Paper.view_count.label("_view_count"),
                latest_expr.label("_latest"),
            )
            .where(*where)
            .cte("matched")
        )

        clean = " ".join(pq.terms)
        latest_col = matched.c._latest.desc().nulls_last()
        if f.sort == "popular":
            order = [matched.c._view_count.desc(), latest_col, matched.c._paper_id.desc()]
        elif f.sort == "year":
            order = [matched.c.year.desc().nulls_last(), latest_col, matched.c.title, matched.c._paper_id.desc()]
        elif f.sort == "latest" or not clean:
            order = [latest_col, matched.c._paper_id.desc()]
        else:
            order = [
                func.similarity(matched.c.title, clean).desc(),
                matched.c.year.desc().nulls_last(),
                latest_col,
                matched.c._paper_id.desc(),
            ]

        paged_fields = [
            "slug",
            "title",
            "year",
            "session",
            "paper_code",
            "kind",
            "language",
            "section",
            "updated_at",
            "university_slug",
            "university_name",
            "exam_name",
            "exam_slug",
            "course_name",
            "course_slug",
            "term_kind",
            "term_number",
            "term_slug",
            "subject_name",
            "subject_slug",
            "thumbnail_key",
        ]
        paged = (
            select(*(getattr(matched.c, name) for name in paged_fields))
            .order_by(*order)
            .limit(size)
            .offset((page - 1) * size)
            .subquery("paged")
        )

        cols = [
            select(func.count()).select_from(matched).scalar_subquery().label("total"),
            _jsonb_agg_subq(
                paged,
                [(name, getattr(paged.c, name)) for name in paged_fields],
            ).label("items"),
        ]

        if with_facets:
            fc_subq = (
                select(
                    matched.c.university_slug.label("u_slug"),
                    matched.c.course_slug.label("c_slug"),
                    matched.c.course_name.label("c_name"),
                    matched.c.university_name.label("u_name"),
                    func.count().label("n"),
                )
                .where(matched.c.course_slug.is_not(None))
                .group_by(
                    matched.c.university_slug,
                    matched.c.course_slug,
                    matched.c.course_name,
                    matched.c.university_name,
                )
                .order_by(func.count().desc())
                .subquery("fc")
            )
            fy_subq = (
                select(matched.c.year.label("year"), func.count().label("n"))
                .where(matched.c.year.is_not(None))
                .group_by(matched.c.year)
                .order_by(matched.c.year.desc())
                .subquery("fy")
            )
            fe_subq = (
                select(
                    matched.c.exam_slug.label("e_slug"),
                    matched.c.exam_name.label("e_name"),
                    func.count().label("n"),
                )
                .where(matched.c.exam_slug.is_not(None))
                .group_by(matched.c.exam_slug, matched.c.exam_name)
                .order_by(func.count().desc())
                .limit(30)
                .subquery("fe")
            )
            fk_subq = (
                select(matched.c.kind.label("kind"), func.count().label("n"))
                .group_by(matched.c.kind)
                .order_by(func.count().desc())
                .subquery("fk")
            )
            cols.extend(
                [
                    _jsonb_agg_subq(
                        fc_subq,
                        [
                            ("u_slug", fc_subq.c.u_slug),
                            ("c_slug", fc_subq.c.c_slug),
                            ("c_name", fc_subq.c.c_name),
                            ("u_name", fc_subq.c.u_name),
                            ("n", fc_subq.c.n),
                        ],
                    ).label("facet_courses"),
                    _jsonb_agg_subq(
                        fy_subq,
                        [("year", fy_subq.c.year), ("n", fy_subq.c.n)],
                    ).label("facet_years"),
                    _jsonb_agg_subq(
                        fe_subq,
                        [
                            ("e_slug", fe_subq.c.e_slug),
                            ("e_name", fe_subq.c.e_name),
                            ("n", fe_subq.c.n),
                        ],
                    ).label("facet_exams"),
                    _jsonb_agg_subq(
                        fk_subq,
                        [("kind", fk_subq.c.kind), ("n", fk_subq.c.n)],
                    ).label("facet_kinds"),
                ]
            )

        row = (await session.execute(select(*cols))).one()._mapping
        total = int(row["total"] or 0)
        items = [_item_from_json(d) for d in _decode_json_list(row["items"])]

        facets: Facets | None = None
        if with_facets:
            facets = Facets(
                courses=[
                    FacetBucket(
                        value=f"{r['u_slug']}/{r['c_slug']}",
                        label=f"{r['c_name']} ({_short(r.get('u_name') or '')})",
                        count=int(r["n"]),
                    )
                    for r in _decode_json_list(row["facet_courses"])
                ],
                exams=[
                    FacetBucket(value=r["e_slug"], label=r["e_name"], count=int(r["n"]))
                    for r in _decode_json_list(row["facet_exams"])
                ],
                years=[
                    FacetBucket(value=str(r["year"]), label=str(r["year"]), count=int(r["n"]))
                    for r in _decode_json_list(row["facet_years"])
                ],
                kinds=[
                    FacetBucket(
                        value=r["kind"],
                        label=str(r["kind"]).replace("_", " ").title(),
                        count=int(r["n"]),
                    )
                    for r in _decode_json_list(row["facet_kinds"])
                ],
            )
        return items, total, facets

    async def search(self, session: AsyncSession, f: SearchFilters, page: int, size: int, *, with_facets: bool = True):
        key = self._cache_key(f, page, size, with_facets)
        now = time.monotonic()
        cached = self._search_cache.get(key)
        if cached and now - cached[0] < SEARCH_CACHE_TTL:
            self._search_cache.move_to_end(key)
            _, c_items, c_total, c_facets = cached
            return list(c_items), c_total, c_facets

        items, total, facets = await self._run_cte_search(session, f, page, size, with_facets=with_facets, fuzzy=False)
        if total == 0:
            pq = parse_query(f.q)
            if any(t.isascii() and t != "mathematics" and (len(t) >= 5 or _typo_pattern(t)) for t in pq.terms):
                items, total, facets = await self._run_cte_search(
                    session, f, page, size, with_facets=with_facets, fuzzy=True
                )

        if total == 0:
            # Long, over-specific queries (often clicked from a suggestion) match nothing because every word must
            # match. Drop the semester/part/year wording first, then trailing words, and show the closest papers.
            relaxed = _TERM_WORDS.sub(" ", f.q)
            attempts = [relaxed] if relaxed.strip() and relaxed.strip() != f.q.strip() else []
            words = relaxed.split()
            while len(words) > 2:
                words = words[:-1]
                attempts.append(" ".join(words))
            for attempt in attempts:
                g = SearchFilters(**{**f.__dict__, "q": attempt})
                items, total, facets = await self._run_cte_search(
                    session, g, page, size, with_facets=with_facets, fuzzy=False
                )
                if total:
                    break

        self._search_cache[key] = (time.monotonic(), items, total, facets)
        while len(self._search_cache) > SEARCH_CACHE_MAX:
            self._search_cache.popitem(last=False)
        return list(items), total, facets

    async def _get_suggest_catalog(
        self, session: AsyncSession
    ) -> tuple[list[tuple[str, str, str, str]], list[tuple[str, str]]]:
        now = time.monotonic()
        if self._suggest_data and now < self._suggest_data[0]:
            return self._suggest_data[1], self._suggest_data[2]

        async with self._suggest_lock:
            now = time.monotonic()
            if self._suggest_data and now < self._suggest_data[0]:
                return self._suggest_data[1], self._suggest_data[2]

            subj_stmt = (
                select(Subject.name, Course.name, Term.kind, Term.number)
                .select_from(Subject)
                .join(Term, Subject.term_id == Term.id)
                .join(Course, Term.course_id == Course.id)
                .where(
                    select(Paper.id)
                    .where(Paper.subject_id == Subject.id, Paper.status == PaperStatus.published)
                    .exists()
                )
                .order_by(Subject.name)
            )
            exam_stmt = (
                select(Exam.name)
                .where(
                    select(Paper.id)
                    .where(Paper.exam_id == Exam.id, Paper.status == PaperStatus.published)
                    .exists()
                )
                .order_by(Exam.name)
            )
            subj_rows = (await session.execute(subj_stmt)).all()
            exam_names = (await session.execute(exam_stmt)).scalars().all()

            subjects: list[tuple[str, str, str, str]] = []
            seen: set[str] = set()
            for subject, course, kind, number in subj_rows:
                kind_s = kind.value if hasattr(kind, "value") else kind
                text = f"{subject} {course} {'Part' if kind_s == 'part' else 'Semester'} {number}"
                if text not in seen:
                    seen.add(text)
                    subjects.append((text, text.lower(), subject.lower(), course.lower()))
            exams = [(name, name.lower()) for name in exam_names]
            self._suggest_data = (time.monotonic() + SUGGEST_CACHE_TTL, subjects, exams)
            return subjects, exams

    async def suggest(self, session: AsyncSession, q: str, limit: int = 6) -> list[str]:
        q_norm = " ".join(re.findall(r"[a-z0-9]+", q.lower()))
        if len(q_norm) < 2:
            return []

        subjects, exams = await self._get_suggest_catalog(session)
        tokens = q_norm.split()

        ranked: list[tuple[int, int, str]] = []
        for text, text_lower, subj_lower, course_lower in subjects:
            if not all(tok in text_lower for tok in tokens):
                continue
            if subj_lower.startswith(q_norm):
                rank = 0
            elif text_lower.startswith(q_norm):
                rank = 1
            elif course_lower.startswith(q_norm):
                rank = 2
            elif q_norm in text_lower:
                rank = 3
            else:
                rank = 4
            ranked.append((rank, len(text), text))

        ranked.sort(key=lambda r: (r[0], r[1], r[2]))
        out: list[str] = [r[2] for r in ranked[:limit]]

        if len(out) < limit:
            exam_ranked: list[tuple[int, str]] = []
            for name, name_lower in exams:
                if name in out:
                    continue
                if all(tok in name_lower for tok in tokens):
                    exam_ranked.append((0 if name_lower.startswith(q_norm) else 1, name))
            exam_ranked.sort(key=lambda r: (r[0], r[1]))
            out.extend(name for _, name in exam_ranked[: limit - len(out)])
        if out:
            return out

        patterns = [re.compile(pattern) if (pattern := _typo_pattern(token)) else None for token in tokens]
        if not any(patterns):
            return []

        candidates = [(text, lower) for text, lower, _, _ in subjects]
        candidates.extend(exams)
        fuzzy_ranked: list[tuple[int, int, str]] = []
        for text, lower in candidates:
            typos = 0
            for token, pattern in zip(tokens, patterns, strict=True):
                if token in lower:
                    continue
                if not pattern or not pattern.search(lower):
                    break
                typos += 1
            else:
                fuzzy_ranked.append((typos, len(text), text))

        fuzzy_ranked.sort()
        return list(dict.fromkeys(text for _, _, text in fuzzy_ranked))[:limit]


_backend: PostgresSearch = PostgresSearch()


def get_search_backend() -> PostgresSearch:
    return _backend


def clear_search_cache() -> None:
    _backend.clear_cache()
