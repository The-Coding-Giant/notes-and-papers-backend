"""Written introductions for the hub pages (exams and boards, courses, semesters, subjects).

These pages were only lists of papers. Each gets a short, factual introduction written from what the database holds about it (the
papers, years, subjects and sections) and nothing else. The result is saved as JSON inside the website repository
(`src/content/intros/exams.json` and `universities.json`, keyed by the page's path), so the page is plain static text.

    python -m app.cli page-intros --kind exam --top 130 --out ../notes-and-papers-frontend-repo/src/content/intros --apply

It is safe to re-run: pages that already have an introduction are skipped. Never run on a visitor's request.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services import llm

PAUSE_SECONDS = 4.5

SYSTEM = (
    "You write a short introduction for one page of 'Notes & Papers', a free website of previous year question papers for Indian "
    "students. You are given facts taken from the website's own catalogue. Use ONLY those facts for anything specific. Never invent "
    "marks, dates, syllabus units, pass marks, exam timetables, results or official rules, and never claim the site is official. "
    "General, safe study advice (how to use past papers, how to plan revision) is welcome. Plain English in simple words, no hype, "
    "no emojis, no markdown, no web addresses. Never open with 'Welcome' or the site name: start with the subject itself, and vary "
    "how each introduction begins."
)

SCHEMA = (
    'Return JSON with these keys: "intro" (two paragraphs separated by a blank line, 130 to 210 words in total: what this page '
    'covers, which years and papers it has, and how a student can use them), "points" (exactly 3 short practical tips, each under '
    '26 words, specific to this page\'s subject area), "faqs" (2 or 3 objects with "q" and "a": questions a student would ask '
    'about these papers, answered only from the facts or with general study advice, each answer under 60 words).'
)


def _clean(value: object, limit: int) -> str:
    return re.sub(r"[*_`#>]", "", str(value or "")).strip()[:limit]


def validate(data: dict) -> dict | None:
    intro = _clean(data.get("intro"), 2000)
    points = [_clean(x, 200) for x in (data.get("points") or []) if str(x).strip()][:3]
    faqs = [
        {"q": _clean(f.get("q"), 160), "a": _clean(f.get("a"), 420)}
        for f in (data.get("faqs") or [])
        if isinstance(f, dict) and str(f.get("q", "")).strip() and str(f.get("a", "")).strip()
    ][:3]
    if len(intro.split()) < 90 or len(points) < 3:
        return None
    blob = " ".join([intro, *points, *[f["q"] + f["a"] for f in faqs]]).lower()
    if "http" in blob or "www." in blob or ".com" in blob or "notesandpapers" in blob:
        return None
    if re.search(r"\bofficial(ly)?\b", blob):
        return None
    return {"intro": intro, "points": points, "faqs": faqs}


def _years(rows: list) -> str:
    ys = sorted({r for r in rows if r})
    return f"{ys[0]} to {ys[-1]}" if len(ys) > 1 else (str(ys[0]) if ys else "not stated")


async def _exam_targets(s: AsyncSession, top: int) -> list[dict]:
    rows = (await s.execute(text(
        "select e.slug, e.name, e.kind, count(p.id) n, coalesce(sum(p.view_count),0) v from exams e "
        "join papers p on p.exam_id = e.id and p.status = 'published' group by e.id order by v desc, n desc limit :t"), {"t": top})).all()
    out = []
    for slug, name, kind, n, _ in rows:
        ps = (await s.execute(text(
            "select year, section from papers where exam_id = (select id from exams where slug=:s) and status='published'"), {"s": slug})).all()
        secs = Counter(x[1] for x in ps if x[1]).most_common(8)
        out.append({"path": f"/exams/{slug}", "file": "exams.json", "facts": [
            ("Page", f"{name} previous year papers"), ("Kind", {"board": "school board", "exam": "competitive exam"}.get(kind, kind)),
            ("Papers on this page", n), ("Years covered", _years([x[0] for x in ps])),
            ("Sections on the page", "; ".join(f"{k} ({v})" for k, v in secs) or "none")]})
    return out


async def _course_targets(s: AsyncSession, top: int) -> list[dict]:
    rows = (await s.execute(text(
        "select u.slug, c.slug, c.name, u.name, count(p.id) n from courses c join universities u on u.id=c.university_id "
        "join papers p on p.course_id=c.id and p.status='published' group by 1,2,3,4 order by n desc limit :t"), {"t": top})).all()
    out = []
    for us, cs, cname, uname, n in rows:
        terms = (await s.execute(text(
            "select t.kind::text, t.number from terms t join courses c on c.id=t.course_id join universities u on u.id=c.university_id "
            "where u.slug=:u and c.slug=:c order by t.number"), {"u": us, "c": cs})).all()
        subs = (await s.execute(text(
            "select sb.name, count(p.id) from subjects sb join terms t on t.id=sb.term_id join courses c on c.id=t.course_id "
            "join universities u on u.id=c.university_id join papers p on p.subject_id=sb.id and p.status='published' "
            "where u.slug=:u and c.slug=:c group by sb.name order by 2 desc limit 14"), {"u": us, "c": cs})).all()
        yrs = (await s.execute(text(
            "select p.year from papers p join courses c on c.id=p.course_id join universities u on u.id=c.university_id "
            "where u.slug=:u and c.slug=:c and p.status='published'"), {"u": us, "c": cs})).all()
        out.append({"path": f"/universities/{us}/{cs}", "file": "universities.json", "facts": [
            ("Page", f"{cname} previous year papers, {uname}"), ("Papers on this page", n),
            ("Years covered", _years([y[0] for y in yrs])),
            ("Terms", ", ".join(f"{k} {num}" for k, num in terms) or "not listed"),
            ("Subjects with the most papers", "; ".join(f"{a} ({b})" for a, b in subs) or "not listed")]})
    return out


async def _term_targets(s: AsyncSession, top: int) -> list[dict]:
    rows = (await s.execute(text(
        "select u.slug, c.slug, t.slug, c.name, u.name, t.kind::text, t.number, t.id, count(p.id) n from terms t "
        "join courses c on c.id=t.course_id join universities u on u.id=c.university_id "
        "join papers p on p.term_id=t.id and p.status='published' group by 1,2,3,4,5,6,7,8 order by n desc limit :t"), {"t": top})).all()
    out = []
    for us, cs, ts, cname, uname, kind, num, tid, n in rows:
        subs = (await s.execute(text(
            "select sb.name, count(p.id) from subjects sb join papers p on p.subject_id=sb.id and p.status='published' "
            "where sb.term_id=:t group by sb.name order by 2 desc limit 20"), {"t": tid})).all()
        yrs = (await s.execute(text("select year from papers where term_id=:t and status='published'"), {"t": tid})).all()
        out.append({"path": f"/universities/{us}/{cs}/{ts}", "file": "universities.json", "facts": [
            ("Page", f"{cname} {kind} {num} previous year papers, {uname}"), ("Papers on this page", n),
            ("Years covered", _years([y[0] for y in yrs])), ("Subjects", "; ".join(f"{a} ({b})" for a, b in subs))]})
    return out


async def _subject_targets(s: AsyncSession, top: int) -> list[dict]:
    rows = (await s.execute(text(
        "select u.slug, c.slug, t.slug, sb.slug, sb.name, sb.paper_code, c.name, u.name, t.kind::text, t.number, sb.id, "
        "count(p.id) n, coalesce(sum(p.view_count),0) v from subjects sb join terms t on t.id=sb.term_id "
        "join courses c on c.id=t.course_id join universities u on u.id=c.university_id "
        "join papers p on p.subject_id=sb.id and p.status='published' group by 1,2,3,4,5,6,7,8,9,10,11 "
        "having count(p.id) >= 2 order by v desc, n desc limit :t"), {"t": top})).all()
    out = []
    for us, cs, ts, ss, sname, code, cname, uname, kind, num, sid, n, _ in rows:
        ps = (await s.execute(text(
            "select year, session from papers where subject_id=:s and status='published' order by year desc nulls last"), {"s": sid})).all()
        out.append({"path": f"/universities/{us}/{cs}/{ts}/{ss}", "file": "universities.json", "facts": [
            ("Page", f"{sname} previous year papers"), ("Course", f"{cname}, {uname}"), ("Term", f"{kind} {num}"),
            ("Paper code", code), ("Papers on this page", n), ("Years covered", _years([x[0] for x in ps])),
            ("Sessions", ", ".join(sorted({x[1] for x in ps if x[1]})) or "not stated")]})
    return out


TARGETS = {"exam": _exam_targets, "course": _course_targets, "term": _term_targets, "subject": _subject_targets}


async def run(session: AsyncSession, *, kind: str, top: int, out_dir: Path, apply: bool = False,
              log_fn: Callable[[str], None] = print) -> dict:
    if not get_settings().gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    targets = await TARGETS[kind](session, top)
    store: dict[str, dict] = {}
    for name in ("exams.json", "universities.json"):
        f = out_dir / name
        store[name] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    todo = [t for t in targets if t["path"] not in store[t["file"]]]
    res = {"candidates": len(targets), "to_write": len(todo), "written": 0, "skipped": 0, "failed": 0}
    log_fn(f"{kind}: {len(targets)} pages, {len(todo)} without an introduction; {'WRITING' if apply else 'DRY RUN'}")
    for i, t in enumerate(todo, 1):
        facts = "\n".join(f"{k}: {v}" for k, v in t["facts"] if v not in (None, ""))
        try:
            raw = await llm.generate_json(SYSTEM, f"Facts:\n{facts}\n\n{SCHEMA}", max_tokens=1400, temperature=0.4)
        except llm.LlmUnavailable as e:
            res["failed"] += 1
            log_fn(f"[{i}/{len(todo)}] {t['path']}: model error ({e})")
            await asyncio.sleep(PAUSE_SECONDS * 2)
            continue
        content = validate(raw)
        if content is None:
            res["skipped"] += 1
            log_fn(f"[{i}/{len(todo)}] {t['path']}: skipped (failed the quality checks)")
        else:
            res["written"] += 1
            store[t["file"]][t["path"]] = content
            log_fn(f"[{i}/{len(todo)}] {t['path']}: ok ({len(content['intro'].split())} words)")
            if apply:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / t["file"]).write_text(json.dumps(store[t["file"]], ensure_ascii=False, indent=1), encoding="utf-8")
        await asyncio.sleep(PAUSE_SECONDS)
    return res
