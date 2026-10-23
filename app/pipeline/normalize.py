"""Stage 8: derive course, term, subject, paper code, year, session and kind from messy source data.

Pure functions only (no DB, no network) so the rules are table-driven testable. Rules first:
regexes + the course alias table. `confidence` is the share of {course, term, subject, year} that were
resolved with certainty; the runner auto-publishes at >= the `auto_publish_confidence` setting (0.8),
which in practice means all four.

Real slugs this must handle (docs/projectflow.md section 5):
    bsc-part-1-optics-1170-3-2023
    babed-bscbed-part-1-childhood-and-growing-up-102-152-2026
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from app.core.text import clip, slugify

KINDS = ("question_paper", "solution", "syllabus", "notes")
KIND_LABEL = {
    "question_paper": "Question Paper",
    "solution": "Solution",
    "syllabus": "Syllabus",
    "notes": "Notes",
}
KIND_SLUG = {"question_paper": "question-paper", "solution": "solution", "syllabus": "syllabus", "notes": "notes"}

_NUM_WORDS = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5, "6th": 6, "7th": 7, "8th": 8,
}
_TERM_WORDS = {"part": "part", "sem": "semester", "semester": "semester"}
# Words that carry no subject information. Never include "year" here: "1st year" is a term phrase.
_NOISE = {
    "question", "questions", "paper", "papers", "pyq", "previous", "year", "years", "uniraj", "rajasthan",
    "university", "download", "pdf", "html", "htm", "free", "solved", "old", "exam", "examination",
    "uor", "uoronline", "pyqonline", "www",
}
_SMALL_WORDS = {"and", "of", "the", "in", "for", "to", "a", "an", "on", "with", "by", "at", "or"}
_SESSION_RE = re.compile(
    r"\b(june|july|december|dec|may|november|nov|march|april|annual|supplementary|re-?appear|backlog)\b"
    r"[\s,/-]*(?:(?:19|20)\d{2})?",
    re.I,
)
_CODE_RE = re.compile(r"paper\s*(?:code|no\.?|number)?\s*[:\-]?\s*([A-Z0-9][A-Z0-9/\-]{2,11})", re.I)
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


# ----------------------------------------------------------------------------------------- data

@dataclass(frozen=True)
class CourseInfo:
    slug: str
    name: str
    aliases: tuple[str, ...] = ()
    scheme: str | None = None  # "annual" | "semester"


@dataclass
class Catalog:
    courses: list[CourseInfo]
    _by_alias: dict[str, CourseInfo] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        for c in self.courses:
            for a in (c.slug, c.name, *c.aliases):
                key = _squash(a)
                if key:
                    self._by_alias.setdefault(key, c)

    def match(self, key: str) -> CourseInfo | None:
        return self._by_alias.get(key)


@dataclass
class Parsed:
    course: CourseInfo | None = None
    term_kind: str | None = None  # part | semester
    term_number: int | None = None
    subject: str | None = None
    paper_code: str | None = None
    year: int | None = None
    session: str | None = None
    kind: str | None = None


@dataclass
class RawInput:
    """What an adapter knows about one paper. Everything optional except `slug` or `title`."""

    slug: str = ""
    title: str = ""
    h1: str = ""
    category: str = ""  # URL path segments / listing context, e.g. "bsc/part-1"
    pdf_text: str = ""


@dataclass
class Normalized:
    course: CourseInfo | None
    term_kind: str | None
    term_number: int | None
    subject_name: str | None
    subject_slug: str | None
    paper_code: str | None
    year: int | None
    session: str | None
    kind: str
    confidence: float

    @property
    def term_slug(self) -> str | None:
        return term_slug(self.term_kind, self.term_number)


def term_slug(kind: str | None, number: int | None) -> str | None:
    return f"{kind}-{number}" if kind and number else None


def term_label(kind: str, number: int) -> str:
    return f"Part {number}" if kind == "part" else f"Semester {number}"


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _tokens(s: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", s.lower()) if t]


def title_case_subject(words: list[str]) -> str:
    out = []
    for i, w in enumerate(words):
        out.append(w if (w in _SMALL_WORDS and i not in (0, len(words) - 1)) else w.capitalize())
    return " ".join(out)


# ----------------------------------------------------------------------------------------- parsing

def _number(tok: str) -> int | None:
    if tok.isdigit():
        n = int(tok)
        return n if 1 <= n <= 12 else None
    return _NUM_WORDS.get(tok)


def _find_term(tokens: list[str]) -> tuple[int, int, str, int, str | None] | None:
    """Returns (start, end, kind, number, hint) of the first term phrase, end exclusive."""
    for i, t in enumerate(tokens):
        m = re.fullmatch(r"(part|sem|semester)(\d{1,2})", t)
        if m:
            return i, i + 1, _TERM_WORDS[m.group(1)], int(m.group(2)), None
        if t in _TERM_WORDS and i + 1 < len(tokens):
            n = _number(tokens[i + 1])
            if n:
                return i, i + 2, _TERM_WORDS[t], n, None
        # "1st year", "first year", "year 1"
        if t in _NUM_WORDS and not t.isdigit() and i + 1 < len(tokens) and tokens[i + 1] == "year":
            return i, i + 2, "part", _NUM_WORDS[t], "year"
        if t.isdigit() and i + 1 < len(tokens) and tokens[i + 1] in ("sem", "semester"):
            n = _number(t)
            if n:
                return i, i + 2, "semester", n, None
        if t in _NUM_WORDS and not t.isdigit() and i + 1 < len(tokens) and tokens[i + 1] in ("sem", "semester"):
            return i, i + 2, "semester", _NUM_WORDS[t], None
        if t == "year" and i + 1 < len(tokens) and _number(tokens[i + 1]) and not _YEAR_RE.fullmatch(tokens[i + 1]):
            return i, i + 2, "part", _number(tokens[i + 1]) or 0, "year"
    return None


def _match_course(tokens: list[str], catalog: Catalog) -> tuple[CourseInfo, int] | None:
    """Longest run of leading tokens whose concatenation is a known alias ("b", "sc" -> "bsc")."""
    for k in range(min(len(tokens), 6), 0, -1):
        c = catalog.match("".join(tokens[:k]))
        if c:
            return c, k
    return None


def parse_text(text: str, catalog: Catalog) -> Parsed:
    """Parse one slug-like or title-like string. Unresolved fields stay None."""
    p = Parsed()
    tokens = _tokens(text)
    if not tokens:
        return p

    # kind
    for t in tokens:
        for kind, words in (("solution", ("solution", "solutions")), ("syllabus", ("syllabus",)), ("notes", ("notes", "note"))):
            if t in words:
                p.kind = kind
    tokens = [t for t in tokens if t not in ("solution", "solutions", "syllabus", "notes", "note")]

    # year: the last 4-digit year-looking token
    for i in range(len(tokens) - 1, -1, -1):
        if _YEAR_RE.fullmatch(tokens[i]):
            p.year = int(tokens[i])
            del tokens[i]
            break

    term = _find_term(tokens)
    before, after = tokens, []
    hint = None
    if term:
        s, e, p.term_kind, p.term_number, hint = term
        before, after = tokens[:s], tokens[e:]

    mc = _match_course(before, catalog)
    if not mc and term:
        mc = _match_course(after, catalog)  # "Part 1 BSc Optics"
        if mc:
            after = after[mc[1]:]
    elif mc:
        before = before[mc[1]:]
    if mc:
        p.course = mc[0]
        # An "N year" phrase cannot be placed on a semester-scheme course, so leave the term unresolved.
        if hint == "year" and p.course.scheme == "semester":
            p.term_kind = p.term_number = None

    words: list[str] = []
    codes: list[str] = []
    for t in [*after, *before] if after else before:
        if t in _NOISE:
            continue
        if t.isdigit():
            codes.append(t)
        elif not codes:
            words.append(t)
    if words:
        p.subject = title_case_subject(words)
    if codes:
        p.paper_code = "-".join(codes)
    return p


def _merge(parts: list[Parsed]) -> Parsed:
    out = Parsed()
    for part in parts:
        for f in ("course", "term_kind", "term_number", "subject", "paper_code", "year", "session", "kind"):
            if getattr(out, f) is None and getattr(part, f) is not None:
                setattr(out, f, getattr(part, f))
        # term kind and number travel together
        if out.term_kind is None or out.term_number is None:
            if part.term_kind and part.term_number:
                out.term_kind, out.term_number = part.term_kind, part.term_number
    return out


def year_from_text(text: str) -> int | None:
    head = text[:1500]
    found = [int(y) for y in _YEAR_RE.findall(head) if 1990 <= int(y) <= datetime.now().year + 1]
    return Counter(found).most_common(1)[0][0] if found else None


def session_from_text(*texts: str) -> str | None:
    for t in texts:
        m = _SESSION_RE.search(t[:1500]) if t else None
        if m:
            return " ".join(m.group(0).split()).title().strip(" ,/-")
    return None


def code_from_text(text: str) -> str | None:
    m = _CODE_RE.search(text[:2000]) if text else None
    if not m:
        return None
    code = m.group(1).strip("-/")
    return code if any(ch.isdigit() for ch in code) else None


def normalize(raw: RawInput, catalog: Catalog) -> Normalized:
    """Combine every clue. Earlier candidates win per field: slug, then title, h1, category."""
    candidates = [parse_text(s, catalog) for s in (raw.slug, raw.title, raw.h1, raw.category) if s]
    # A category like "bsc/part-1" has no subject; parse it last so it only fills gaps.
    p = _merge(candidates)

    if p.year is None and raw.pdf_text:
        p.year = year_from_text(raw.pdf_text)
    if p.paper_code is None and raw.pdf_text:
        p.paper_code = code_from_text(raw.pdf_text)
    p.session = session_from_text(raw.title, raw.pdf_text)

    kind = p.kind or "question_paper"
    subject_slug = slugify(p.subject) if p.subject else None
    resolved = [
        p.course is not None,
        p.term_kind is not None and p.term_number is not None,
        bool(subject_slug),
        p.year is not None,
    ]
    return Normalized(
        course=p.course,
        term_kind=p.term_kind,
        term_number=p.term_number,
        subject_name=p.subject,
        subject_slug=subject_slug,
        paper_code=p.paper_code,
        year=p.year,
        session=p.session,
        kind=kind,
        confidence=round(sum(resolved) / len(resolved), 2),
    )


# ----------------------------------------------------------------------------------------- output text

def build_slug(n: Normalized) -> str | None:
    """`{course}-{term}-{subject}-{year}-question-paper` (docs/projectflow.md section 8)."""
    if not (n.course and n.term_slug and n.subject_slug):
        return None
    parts = [n.course.slug, n.term_slug, n.subject_slug]
    if n.year:
        parts.append(str(n.year))
    parts.append(KIND_SLUG[n.kind])
    return slugify("-".join(parts))


def build_title(n: Normalized, fallback: str) -> str:
    if not (n.course and n.term_kind and n.term_number and n.subject_name):
        return clip(fallback.strip() or "Untitled paper", 200)
    bits = [n.course.name, term_label(n.term_kind, n.term_number), n.subject_name]
    if n.year:
        bits.append(str(n.year))
    bits.append(KIND_LABEL[n.kind])
    return " ".join(bits)


def build_meta(n: Normalized, university: str = "Rajasthan University") -> tuple[str | None, str | None]:
    """Templates from docs/projectflow.md section 10 (paper row). <= 60 / <= 155 chars."""
    if not (n.course and n.term_kind and n.term_number and n.subject_name):
        return None, None
    label = term_label(n.term_kind, n.term_number)
    year = f"{n.year} " if n.year else ""
    kind = KIND_LABEL[n.kind]
    title = clip(f"{n.subject_name} {year}{kind} - {n.course.name} {label} {university}", 60)
    code = f" Paper code {n.paper_code}." if n.paper_code else ""
    desc = clip(
        f"{n.subject_name} {n.course.name} {label} {year}{kind.lower()} PDF.{code} View online or download free.",
        155,
    )
    return title, desc
