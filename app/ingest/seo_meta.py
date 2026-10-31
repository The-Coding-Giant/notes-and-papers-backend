"""Search-engine metadata for every paper, stored in the database (so it can be reviewed and edited in the admin).

For each paper without its own metadata we write `meta_title` (at most 58 characters, so it is never cut off in search
results), `meta_description` (at most 155) and `meta_keywords`. Papers that would get the same title as another paper
(same subject and year in different branches, sessions or sets) get the detail that tells them apart. Values an admin has
edited are never overwritten (use --force to rebuild everything).

    python -m app.cli seo-meta            # only papers that have none yet
    python -m app.cli seo-meta --force    # rebuild all

The website reads these fields for the page <title>, <meta name="description">, <meta name="keywords">, Open Graph and the
JSON-LD of the paper page.
"""

from __future__ import annotations

import logging
import re
from collections import Counter

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)
MAX_TITLE = 68  # a search result shows about 60 characters; stay under it so the important words are never cut
MAX_DESC = 160
KIND = {
    "question_paper": "Question Paper", "solution": "Solution", "syllabus": "Syllabus", "notes": "Notes",
    "mock_test": "Mock Test", "answer_key": "Answer Key",
}
TERM = {"part": "Part", "semester": "Sem", "year": "Year"}


def _short_university(name: str) -> str:
    """"Rajasthan Technical University (RTU)" -> "RTU Kota", "Rajasthan University" -> "UNIRAJ"."""
    low = name.lower()
    if "rajasthan technical" in low or "rtu" in low:
        return "RTU Kota"
    if "rajasthan university" in low or "uniraj" in low:
        return "UNIRAJ"
    return "".join(w[0] for w in name.split() if w[0].isupper()) or name


def _short_course(name: str) -> str:
    """"B.Tech CS Related (AI AIDS AIML IT)" -> "B.Tech CS Related": the brackets only list sub-branches."""
    return " ".join(re.sub(r"\([^)]*\)", "", name).split()) or name


def _clip(s: str, n: int) -> str:
    s = " ".join(s.split())
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    return (cut[: cut.rfind(" ")] if cut.rfind(" ") > n * 0.6 else cut).rstrip(" ,-(|") + "…"


def _trim_words(s: str, n: int) -> str:
    """Cut a title to n characters at a word boundary, no ellipsis."""
    s = " ".join(s.split())
    if len(s) <= n:
        return s
    cut = s[:n]
    return (cut[: cut.rfind(" ")] if cut.rfind(" ") > n * 0.6 else cut).rstrip(" ,-(|")


def _first_fit(options: list[str], n: int) -> str | None:
    for o in options:
        o = " ".join(o.split()).strip(" -|")
        if o and len(o) <= n:
            return o
    return None


def build_meta(r: dict, *, distinguish: bool = False) -> tuple[str, str, list[str]]:
    """(title, description, keywords) from one paper's facts. `distinguish` adds the details that set a paper apart
    from others with the same subject and year (paper code, branch, session)."""
    kind = KIND.get(r["kind"], "Question Paper")
    year, session, code, lang = r["year"], r["session"], r["paper_code"], r["language"]
    when = " ".join(x for x in (session, str(year) if year else "") if x)
    kw: list[str] = []

    if r["course_name"]:  # a university paper
        uni = r["university_name"] or ""
        short = _short_university(uni) if uni else ""
        course = _short_course(r["course_name"])
        term = f"{TERM.get(r['term_kind'], '')} {r['term_number']}".strip() if r["term_kind"] and r["term_number"] else ""
        subject = r["subject_name"] or r["title"]
        where = " ".join(x for x in (course, term) if x)
        code_part = f" ({code})" if code else ""
        head = f"{subject} {when}".strip()
        if distinguish:
            # Same words as another paper: lead with what is different.
            options = [
                f"{subject}{code_part} {when} {kind} - {where}",
                f"{subject}{code_part} {when} {kind} - {course}",
                f"{subject} {when} {kind} - {where} {short}",
                f"{subject} {when} {kind} - {where}",
                f"{subject}{code_part} {when} {kind}",
            ]
        else:
            options = [
                f"{head} {kind} PDF - {where} | {short}",
                f"{head} {kind} - {where} | {short}",
                f"{head} {kind} - {where}",
                f"{head} {kind} PDF - {short}",
                f"{head} {kind} - {short}",
                f"{head} {kind} PDF",
                f"{head} {kind}",
            ]
        title = _first_fit(options, MAX_TITLE) or _trim_words(f"{head} {kind}", MAX_TITLE)

        base = f"{subject}{code_part} {when} {kind.lower()} PDF for {where}, {uni or short}".strip(", ")
        desc = _first_fit(
            [
                f"Download {base}. Free, clean PDF with other years of the same subject.",
                f"Download {base}. Free, clean PDF.",
                f"Download {base}.",
                f"Download {subject} {when} {kind.lower()} PDF for {where}, {short}. Free and clean.",
            ],
            MAX_DESC,
        ) or _clip(f"Download {base}.", MAX_DESC)
        kw += [subject, f"{subject} {kind.lower()}", f"{subject} {kind.lower()} pdf", f"{where} {kind.lower()}",
               f"{subject} {year}" if year else "", code or "", uni, short, f"{course} previous year paper", "PYQ", "PDF download"]
        if "rajasthan university" in uni.lower():
            kw += ["UNIRAJ", "UOR", "RU Jaipur", f"UNIRAJ {course}", f"UNIRAJ {subject}"]
        elif "rajasthan technical" in uni.lower():
            kw += ["RTU Kota", f"RTU {course}", f"RTU {subject}"]
    else:  # an exam / board paper
        exam = " ".join((r["exam_name"] or "").split())  # some exams have a blank name
        t = " ".join((r["title"] or "").split())
        exam_short = exam
        named = bool(exam) and (exam.split()[0].lower().strip("-") in t.lower())
        extra = " ".join(x for x in (f"({code})" if code and distinguish and code not in t else "", lang if distinguish and lang and lang not in t else "") if x)
        t_plus = f"{t} {extra}".strip()
        options = [
            f"{t_plus} - {exam_short} PYQ PDF" if exam and not named else "",
            f"{t_plus} - Previous Year Paper PDF",
            f"{t_plus} Question Paper PDF" if "paper" not in t.lower() else "",
            f"{t_plus} PDF",
            t_plus,
        ]
        title = _first_fit(options, MAX_TITLE) or _trim_words(t_plus, MAX_TITLE)
        from_exam = f" from {exam}" if exam and not named else ""
        base = f"{t_plus}{from_exam}"
        desc = _first_fit(
            [
                f"Download {base} previous year {kind.lower()} as a PDF{f' ({when})' if when else ''}{f', {lang}' if lang else ''}. "
                f"Free, with other papers of the same exam.",
                f"Download {base} previous year {kind.lower()} PDF{f' ({when})' if when else ''}. Free and clean.",
                f"Download {base} {kind.lower()} PDF. Free.",
            ],
            MAX_DESC,
        ) or _clip(f"Download {base} {kind.lower()} PDF. Free.", MAX_DESC)
        kw += [t, exam, f"{exam} {kind.lower()}" if exam else "", f"{exam} {year}" if exam and year else "", f"{exam} PYQ" if exam else "",
               f"{t} pdf", lang or "", "previous year paper", "PYQ", "PDF download"]

    seen, keywords = set(), []
    for k in kw:
        k = " ".join(str(k).split())
        if k and k.lower() not in seen:
            seen.add(k.lower())
            keywords.append(k)
    return title, desc, keywords[:12]


SQL = """
select p.id, p.title, p.kind, p.year, p.session, p.paper_code, p.language,
       c.name as course_name, u.name as university_name, t.kind::text as term_kind, t.number as term_number,
       s.name as subject_name, e.name as exam_name
from papers p
left join courses c on c.id = p.course_id
left join universities u on u.id = c.university_id
left join terms t on t.id = p.term_id
left join subjects s on s.id = p.subject_id
left join exams e on e.id = p.exam_id
where p.status = 'published'
"""


def _common_prefix_words(titles: list[str]) -> list[str]:
    split = [t.split() for t in titles]
    out: list[str] = []
    for words in zip(*split, strict=False):
        if len({w.lower() for w in words}) != 1:
            break
        out.append(words[0])
    return out


def build_all(rows: list[dict]) -> dict:
    """Metadata for many papers at once, so papers that would share a title are told apart."""
    built = {r["id"]: build_meta(r) for r in rows}
    counts = Counter(v[0].lower() for v in built.values())
    for r in rows:
        if counts[built[r["id"]][0].lower()] > 1:
            built[r["id"]] = build_meta(r, distinguish=True)
    # Still the same? A long name was cut before the part that differs (year, set, shift). Keep that part visible.
    by_title: dict[str, list[dict]] = {}
    for r in rows:
        by_title.setdefault(built[r["id"]][0].lower(), []).append(r)
    for group in by_title.values():
        if len(group) < 2:
            continue
        raws = [" ".join((g["title"] or "").split()) for g in group]
        prefix = _common_prefix_words(raws)
        for g, raw in zip(group, raws, strict=True):
            tail = " ".join(raw.split()[len(prefix) :])
            if not tail or len(tail) > 40:
                continue
            head = _trim_words(" ".join(prefix), max(MAX_TITLE - len(tail) - 1, 0))
            if len(head) >= 18:
                title, desc, kw = built[g["id"]]
                built[g["id"]] = (f"{head} {tail}", desc, kw)
    return built


async def fill_seo_meta(session: AsyncSession, *, force: bool = False, batch: int = 500) -> int:
    """Write metadata for papers that have none (or for all with force). Returns how many papers were updated."""
    everything = [dict(r) for r in (await session.execute(text(SQL))).mappings().all()]
    built = build_all(everything)  # titles are made unique across all published papers, not only the ones being filled
    if force:
        todo = everything
    else:
        missing = {r[0] for r in (await session.execute(text(
            "select id from papers where status = 'published' and (meta_title is null or meta_description is null)"))).all()}
        todo = [r for r in everything if r["id"] in missing]
    n = 0
    for i in range(0, len(todo), batch):
        params = [{"id": r["id"], "t": built[r["id"]][0], "d": built[r["id"]][1], "k": built[r["id"]][2]} for r in todo[i : i + batch]]
        await session.execute(
            text("update papers set meta_title = :t, meta_description = :d, meta_keywords = :k where id = :id"
                 if force else
                 "update papers set meta_title = coalesce(meta_title, :t), meta_description = coalesce(meta_description, :d), "
                 "meta_keywords = case when coalesce(array_length(meta_keywords, 1), 0) = 0 then :k else meta_keywords end where id = :id"),
            params,
        )
        n += len(params)
    await session.commit()
    log.info("seo metadata written for %d papers", n)
    return n
