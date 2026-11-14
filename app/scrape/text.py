"""Pure text helpers: titles, years, sessions, paper codes, subject extraction. No I/O, easy to reason about."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote

from app.scrape.metadata import recover_metadata

MONTHS = {
    "jan": "Jan", "january": "Jan", "feb": "Feb", "february": "Feb", "mar": "Mar", "march": "Mar", "apr": "Apr",
    "april": "Apr", "may": "May", "jun": "Jun", "june": "Jun", "jul": "Jul", "july": "Jul", "aug": "Aug",
    "august": "Aug", "sep": "Sep", "sept": "Sep", "september": "Sep", "oct": "Oct", "october": "Oct", "nov": "Nov",
    "november": "Nov", "dec": "Dec", "december": "Dec",
}
MONTH_NUM = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
SMALL_WORDS = {"and", "of", "in", "to", "the", "for", "on", "a", "an", "or", "by", "at", "with", "from", "vs", "via"}
ACRONYMS = {
    "bca", "bba", "ba", "bsc", "bcom", "mba", "mca", "mcom", "msc", "bed", "ma", "llb", "llm", "bped", "mped", "me", "be",
    "gate", "neet", "jee", "nda", "upsc", "ssc", "cuet", "cat", "clat", "ctet", "tet", "mptet", "net", "ugc", "pyq", "mp",
    "up", "cg", "rpsc", "rpf", "sbi", "aibe", "gpat", "nmms", "ntse", "jnvst", "ncc", "dsc", "dse", "sec", "aec", "vac",
    "sed", "mdc", "cs", "ec", "ee", "ce", "ict", "it", "hrm", "uppsc", "mppsc", "cse", "ese", "cds", "capf",
    "cms", "ifs", "cbi", "dsp", "ldce", "csir", "ibps", "rrb", "ntpc", "iit", "nit", "aiims", "pet", "anm", "reet",
    "ptet", "bstc", "deled", "caiib", "jaiib", "wbjee", "kpsc", "mpsc", "upsssc", "nlsat", "cmat", "adpo", "norcet",
    "niper", "aissee", "rms", "nso", "agniveer",
}
_YEAR = re.compile(r"^(19[89]\d|20[0-4]\d)$")
# words that appear in codes right next to digits ("bca 51t 101", "bed a2", "aec 52t 103")
CODE_WORDS = {
    "bca", "bba", "bed", "bcom", "mcom", "ba", "ma", "msc", "mca", "sec", "aec", "vac", "sed", "dsc", "dse", "mdc", "gen",
    "cc", "ic", "vc", "ge", "dc", "ability", "skill",
}


def split_slug(slug: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", unquote(slug).lower()) if t]


def smart_title(tokens: list[str] | str) -> str:
    """"programming in c" -> "Programming in C"; keeps well known acronyms and codes upper-case."""
    toks = tokens.split() if isinstance(tokens, str) else list(tokens)
    out: list[str] = []
    for i, t in enumerate(toks):
        if any(ch.isdigit() for ch in t):
            out.append(t.upper() if re.fullmatch(r"[0-9]+[a-z]{1,2}|[a-z]{1,2}[0-9]+[a-z]?", t) else t)
        elif t in ACRONYMS or (len(t) <= 2 and t not in SMALL_WORDS):
            out.append(t.upper())
        elif t in SMALL_WORDS and 0 < i < len(toks) - 1:
            out.append(t)
        else:
            out.append(t.capitalize())
    return " ".join(out)


def clean_link_text(text: str) -> str:
    """"NEET-QUESTION-PAPER-SET-11 (HINDI-MEDIUM)" -> "NEET Question Paper Set 11 (Hindi Medium)"."""
    text = " ".join(unquote(text).split())
    if not text:
        return ""

    def conv(chunk: str) -> str:
        return smart_title([t for t in re.split(r"[-_\s]+", chunk.lower()) if t])

    # keep parenthesised qualifiers readable
    parts = re.split(r"(\([^)]*\))", text)
    return " ".join(p for p in (conv(p[1:-1]).join("()") if p.startswith("(") else conv(p) for p in parts) if p)


def find_year(tokens: list[str]) -> int | None:
    years = [int(t) for t in tokens if _YEAR.match(t)]
    return years[-1] if years else None


@dataclass
class UorSlug:
    subject: str | None
    paper_code: str | None
    year: int | None
    session: str | None
    flags: list[str] = field(default_factory=list)


def _find_term_end(tokens: list[str]) -> int | None:
    """Index just after the term phrase ("part-1", "1-sem", "2-year", "sem-3"), or None."""
    for i, t in enumerate(tokens):
        if t == "part" and i + 1 < len(tokens) and tokens[i + 1].isdigit():
            return i + 2
        if t.isdigit() and i + 1 < len(tokens) and tokens[i + 1] in ("sem", "semester", "year"):
            return i + 2
        if t in ("sem", "semester") and i + 1 < len(tokens) and tokens[i + 1].isdigit():
            return i + 2
    return None


def parse_uor_slug(slug: str) -> UorSlug:
    """bca-1-sem-programming-in-c-bca-51t-101-dec-2024 -> subject "Programming in C", code "BCA-51T-101", Dec 2024.

    Tail grammar (read from the end): [year] [month] [n] <code run> <subject words>. Anything ambiguous gets a flag.
    """
    tokens = split_slug(slug)
    flags: list[str] = []
    end = _find_term_end(tokens)
    body = tokens[end:] if end is not None else tokens[:]
    if end is None:
        flags.append("no_term_in_slug")
    else:  # a paper shared by several parts: "mcom-part-1-part-2-business-budgeting-..."
        while (nxt := _find_term_end(body)) is not None and _find_term_end(body[:nxt]) == nxt and nxt <= 2:
            body = body[nxt:]

    year = session = None
    # up to three trailing tokens drawn from {year, month, 'n'} in any order
    for _ in range(3):
        if body and _YEAR.match(body[-1]) and year is None:
            year = int(body.pop())
        elif body and body[-1] in MONTHS and session is None:
            session = MONTHS[body.pop()]
        elif body and body[-1] == "n" and "new_syllabus" not in flags:
            body.pop()
            flags.append("new_syllabus")
        else:
            break

    code_tokens: list[str] = []
    while body:
        tok = body[-1]
        has_digit = any(ch.isdigit() for ch in tok)
        short_suffix = len(tok) <= 2 and tok.isalpha() and len(body) > 1 and any(ch.isdigit() for ch in body[-2])
        if has_digit or short_suffix:
            code_tokens.insert(0, body.pop())
        else:
            break
    while code_tokens and body and body[-1] in CODE_WORDS and len(body) > 1:
        code_tokens.insert(0, body.pop())
    paper_code = "-".join(code_tokens).upper() or None

    subject = smart_title(body) if body else None
    if subject is None:
        flags.append("no_subject")
    elif len(body) == 1 and len(body[0]) <= 3:
        flags.append("short_subject")
    if year is None:
        flags.append("no_year")
    return UorSlug(subject, paper_code, year, session, flags)


@dataclass
class ExamMeta:
    year: int | None
    session: str | None
    exam_date: str | None
    language: str | None
    tags: list[str]


def parse_exam_slug(slug: str) -> ExamMeta:
    """Light extraction from names like neet-question-paper-sushrut-code-50-hindi-medium-with-answer-21-jun-2026."""
    t = split_slug(slug)
    recovered = recover_metadata(slug, "", "question_paper")
    year = find_year(t) or recovered.get("year")
    month = day = None
    for i, tok in enumerate(t):
        if tok in MONTHS:
            month = MONTHS[tok]
            if i > 0 and t[i - 1].isdigit() and 1 <= int(t[i - 1]) <= 31:
                day = int(t[i - 1])
            break
    exam_date = recovered["exam_date"].isoformat() if recovered.get("exam_date") else None
    if year and month and day:
        exam_date = f"{year:04d}-{MONTH_NUM[month]:02d}-{day:02d}"
    language = "Hindi" if "hindi" in t or ("hm" in t) else "English" if "english" in t or ("em" in t and "medium" in t) else None
    tags = [x for x in ("answer", "key", "solution", "shift", "set", "code", "mock", "syllabus", "notes") if x in t]
    return ExamMeta(year, month, exam_date, language, tags)


def classify_resource(section: str, title: str) -> str:
    """question_paper | mock_test | syllabus | notes | answer_key | solution, from the section heading, then the title."""
    sec = section.upper()
    ttl = title.upper()
    for needle, kind in (("MOCK", "mock_test"), ("SYLLABUS", "syllabus"), ("NOTES", "notes")):
        if needle in sec:
            return kind
    for needle, kind in (("MOCK", "mock_test"), ("SAMPLE PAPER", "mock_test"), ("SAMPLE-PAPER", "mock_test"), ("SYLLABUS", "syllabus")):
        if needle in ttl:
            return kind
    if "ANSWER KEY" in ttl.replace("-", " ") and "QUESTION" not in ttl and "PAPER" not in ttl:
        return "answer_key"
    if re.search(r"\bSOLUTIONS?\b", ttl.replace("-", " ")) and "QUESTION" not in ttl:
        return "solution"
    return "question_paper"


def slugify(text: str) -> str:
    return "-".join(split_slug(text))
