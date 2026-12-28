"""Written overview of the most visited papers, shown on the paper page above the download button.

The model is given the paper's own PDF (the verified original from the Telegram backup) and the facts the database holds, and writes:
an "about" text, the exam pattern (only if the paper shows it), the topics it covers, three study tips and a few FAQs. It is told to use
only what the PDF and the facts say. Each result is checked (length, no web addresses, enough topics) before it is saved in
`paper_content`; a paper that fails the checks gets no overview, so the page just stays as it was.
Run on this machine or in a scheduled job: `python -m app.cli paper-articles --top 300 --apply`. Never on a visitor's request.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Callable

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import File, Paper, PaperContent, PaperStatus
from app.ingest.new_bucket import _source
from app.services import llm

log = logging.getLogger(__name__)
PAUSE_SECONDS = 5.0  # the free model allowance is about 15 requests a minute

SYSTEM = (
    "You write the overview of one previous year question paper for 'Notes & Papers', a free website for Indian students. "
    "You are given the paper's PDF (ignore the cover pages and any website names on them) and some facts. Use ONLY what the PDF and the "
    "facts show. Never invent marks, sections, topics, dates, or numbers: if the PDF does not show something, leave that part empty. "
    "Write plain, helpful English in simple words, no hype, no emojis, no markdown, no web addresses. Names of topics and questions may "
    "stay in the language of the paper."
)

SCHEMA = (
    'Return JSON with these keys: "about" (two short paragraphs separated by a blank line, 110 to 170 words in total: what this paper is, '
    'who should practise with it, and what kind of questions it asks), "pattern" (up to 80 words on the sections, number of questions, '
    'marks and time exactly as the PDF shows them, or an empty string if it does not show them), "topics" (4 to 10 short topic names '
    'that the questions really cover), "tips" (exactly 3 study tips, each under 28 words, tied to those topics), "faqs" (2 or 3 objects '
    'with "q" and "a": questions a student would ask about this paper, answered from the PDF and the facts only).'
)


def _facts(paper: Paper, exam: str | None, pages: int | None) -> str:
    rows = [("Title", paper.title), ("Exam or board", exam), ("Year", paper.year), ("Session", paper.session),
            ("Paper code", paper.paper_code), ("Kind", paper.kind.value if hasattr(paper.kind, "value") else paper.kind),
            ("Pages", pages), ("Section", paper.section)]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)


def _hash(paper: Paper, file_sha: str | None) -> str:
    return hashlib.sha256(f"{paper.title}|{paper.year}|{paper.paper_code}|{file_sha}".encode()).hexdigest()[:24]


def _clean(text: object, limit: int) -> str:
    t = re.sub(r"[*_`#>]", "", str(text or "")).strip()
    return t[:limit]


def validate(data: dict) -> dict | None:
    """The cleaned content, or None when it is not good enough to show."""
    about = _clean(data.get("about"), 1600)
    topics = [_clean(x, 80) for x in (data.get("topics") or []) if str(x).strip()][:10]
    tips = [_clean(x, 220) for x in (data.get("tips") or []) if str(x).strip()][:3]
    faqs = [{"q": _clean(f.get("q"), 160), "a": _clean(f.get("a"), 420)} for f in (data.get("faqs") or [])
            if isinstance(f, dict) and str(f.get("q", "")).strip() and str(f.get("a", "")).strip()][:3]
    pattern = _clean(data.get("pattern"), 600)
    if len(about) < 350 or len(topics) < 3 or len(tips) < 2:
        return None
    blob = " ".join([about, pattern, *topics, *tips, *[f["q"] + f["a"] for f in faqs]]).lower()
    if "http" in blob or "www." in blob or "notesandpapers" in blob or ".com" in blob:
        return None
    return {"about": about, "pattern": pattern, "topics": topics, "tips": tips, "faqs": faqs}


async def run(session: AsyncSession, *, top: int = 300, apply: bool = False, log_fn: Callable[[str], None] = print) -> dict:
    if not get_settings().gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    from app.db.models import Exam, Setting

    rows = (await session.execute(
        select(Paper, File, Exam.name)
        .join(File, Paper.file_id == File.id).outerjoin(Exam, Paper.exam_id == Exam.id)
        .outerjoin(PaperContent, PaperContent.paper_id == Paper.id)
        .where(Paper.status == PaperStatus.published, PaperContent.paper_id.is_(None), File.pages.is_not(None))
        .order_by(
            # 0: pages Google already shows; 1: the current-cycle board papers that look like them (RBSE half-yearly,
            # model and unit-test papers dated 2026/2027); 2: everything else, most visited first
            case(
                (Paper.slug.in_(select(func.jsonb_array_elements_text(Setting.value)).where(Setting.key == "seo_protected_slugs")), 0),
                (Paper.slug.op("~")(r"^rajasthan-board-.*(half-yearly|hy|model|unit-test|pre-board).*-202[67]$"), 1),
                else_=2,
            ),
            Paper.view_count.desc(), Paper.id,
        )
        .limit(top)
    )).all()
    out = {"selected": len(rows), "written": 0, "skipped": 0, "failed": 0}
    log_fn(f"{len(rows)} paper(s) without an overview, most visited first; {'WRITING' if apply else 'DRY RUN (nothing saved)'}")
    for i, (paper, file, exam) in enumerate(rows, 1):
        tag = f"[{i}/{len(rows)}] {paper.slug[:70]}"
        data, origin = await _source(get_settings(), file.r2_key, file.sha256, file.backup_telegram_file_id, skip_old=True)
        if data is None:
            out["skipped"] += 1
            log_fn(f"{tag}: skipped (the original PDF could not be read)")
            continue
        prompt = f"Facts:\n{_facts(paper, exam, file.pages)}\n\n{SCHEMA}"
        try:
            raw = await llm.generate_json(SYSTEM, prompt, pdf=data, max_tokens=1400, temperature=0.4)
        except llm.LlmUnavailable as e:
            out["failed"] += 1
            log_fn(f"{tag}: model error ({e})")
            await asyncio.sleep(PAUSE_SECONDS * 2)
            continue
        content = validate(raw)
        if content is None:
            out["skipped"] += 1
            log_fn(f"{tag}: skipped (the answer did not pass the quality checks)")
        else:
            if not apply:
                log_fn("  " + repr(content)[:1500])
            if apply:
                stmt = insert(PaperContent).values(paper_id=paper.id, content=content, facts_hash=_hash(paper, file.sha256),
                                                   model=get_settings().gemini_model)
                await session.execute(stmt.on_conflict_do_update(
                    index_elements=["paper_id"], set_={"content": stmt.excluded.content, "facts_hash": stmt.excluded.facts_hash,
                                                       "model": stmt.excluded.model}))
                await session.commit()
            out["written"] += 1
            log_fn(f"{tag}: ok ({len(content['about'].split())} words, {len(content['topics'])} topics)")
        await asyncio.sleep(PAUSE_SECONDS)
    return out
