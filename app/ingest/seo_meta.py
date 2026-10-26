"""Search-engine metadata for every paper, stored in the database (so it can be reviewed and edited in the admin).

For each paper without its own metadata we write `meta_title` (about 60 characters), `meta_description` (about 155) and
`meta_keywords`. Values an admin has edited are never overwritten (use --force to rebuild everything).

    python -m app.cli seo-meta            # only papers that have none yet
    python -m app.cli seo-meta --force    # rebuild all

The website reads these fields for the page <title>, <meta name="description">, <meta name="keywords">, Open Graph and the
JSON-LD of the paper page.
"""

from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)
KIND = {
    "question_paper": "Question Paper", "solution": "Solution", "syllabus": "Syllabus", "notes": "Notes",
    "mock_test": "Mock Test", "answer_key": "Answer Key",
}
TERM = {"part": "Part", "semester": "Semester", "year": "Year"}


def _short_university(name: str) -> str:
    """"Rajasthan Technical University (RTU)" -> "RTU", "Rajasthan University" -> "UNIRAJ"."""
    low = name.lower()
    if "rajasthan technical" in low or "rtu" in low:
        return "RTU Kota"
    if "rajasthan university" in low or "uniraj" in low:
        return "UNIRAJ"
    return "".join(w[0] for w in name.split() if w[0].isupper()) or name


def _clip(s: str, n: int) -> str:
    s = " ".join(s.split())
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    return (cut[: cut.rfind(" ")] if cut.rfind(" ") > n * 0.6 else cut).rstrip(" ,-(") + "…"


def build_meta(r: dict) -> tuple[str, str, list[str]]:
    """(title, description, keywords) from one paper's facts."""
    kind = KIND.get(r["kind"], "Question Paper")
    year, session, code, lang = r["year"], r["session"], r["paper_code"], r["language"]
    when = " ".join(x for x in (session, str(year) if year else "") if x)
    kw: list[str] = []

    if r["course_name"]:  # a university paper
        uni = r["university_name"] or ""
        short = _short_university(uni) if uni else ""
        term = f"{TERM.get(r['term_kind'], '')} {r['term_number']}".strip() if r["term_kind"] and r["term_number"] else ""
        subject = r["subject_name"] or r["title"]
        head = f"{subject} {year or ''} {kind}".replace("  ", " ").strip()
        where = " ".join(x for x in (r["course_name"], term) if x)
        # Most specific first; drop the least important words until it fits.
        title = next((t for t in (f"{head} - {where} {short}", f"{head} - {where}", f"{head} - {short}", head) if len(t.strip()) <= 62), head)
        base = f"Download the {subject}{f' ({code})' if code else ''} {when} {kind.lower()} PDF for {where}{f', {uni}' if uni else ''}."
        desc = next((d for d in (f"{base} Free previous year paper with other years of the same subject.", f"{base} Free previous year paper.", base)
                     if len(" ".join(d.split())) <= 158), base)
        kw += [subject, f"{subject} {kind.lower()}", f"{where} {kind.lower()}", f"{subject} {year}" if year else "", code or "",
               uni, short, f"{r['course_name']} previous year paper", "PYQ", "PDF download"]
        if "rajasthan university" in uni.lower():
            kw += ["UNIRAJ", "UOR", "RU Jaipur", f"UNIRAJ {r['course_name']}", f"UNIRAJ {subject}"]
        elif "rajasthan technical" in uni.lower():
            kw += ["RTU Kota", f"RTU {r['course_name']}", f"RTU {subject}"]
    else:  # an exam / board paper
        exam = r["exam_name"] or ""
        t = r["title"]
        full = t if exam and exam.lower() in t.lower() else f"{t} - {exam}".strip(" -")
        title = next((x for x in (full, t) if len(x) <= 62), t)
        base = (f"Download the {t}{f' from {exam}' if exam and exam.lower() not in t.lower() else ''} previous year "
                f"{kind.lower()} as a PDF{f' ({when})' if when else ''}{f', {lang}' if lang else ''}.")
        desc = next((d for d in (f"{base} Free with an account, with other papers of the same exam.", f"{base} Free with an account.", base)
                     if len(" ".join(d.split())) <= 158), base)
        kw += [t, exam, f"{exam} {kind.lower()}" if exam else "", f"{exam} {year}" if exam and year else "", f"{exam} PYQ" if exam else "",
               lang or "", "previous year paper", "PYQ", "PDF download"]
    seen, keywords = set(), []
    for k in kw:
        k = " ".join(str(k).split())
        if k and k.lower() not in seen:
            seen.add(k.lower())
            keywords.append(k)
    return _clip(title, 62), _clip(desc, 158), keywords[:12]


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


async def fill_seo_meta(session: AsyncSession, *, force: bool = False, batch: int = 500) -> int:
    """Write metadata for papers that have none (or for all with force). Returns how many papers were updated."""
    where = "" if force else " and (p.meta_title is null or p.meta_description is null)"
    rows = (await session.execute(text(SQL + where))).mappings().all()
    n = 0
    for i in range(0, len(rows), batch):
        params = []
        for r in rows[i : i + batch]:
            title, desc, kw = build_meta(dict(r))
            params.append({"id": r["id"], "t": title, "d": desc, "k": kw})
        await session.execute(
            text("update papers set meta_title = coalesce(:t, meta_title), meta_description = :d, meta_keywords = :k where id = :id"
                 if force else
                 "update papers set meta_title = coalesce(meta_title, :t), meta_description = coalesce(meta_description, :d), "
                 "meta_keywords = case when coalesce(array_length(meta_keywords, 1), 0) = 0 then :k else meta_keywords end where id = :id"),
            params,
        )
        n += len(params)
    await session.commit()
    log.info("seo metadata written for %d papers", n)
    return n
