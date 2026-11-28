"""Read the text of scanned papers.

Some PDFs are only page pictures (no text layer), so the paper page had nothing to show and search engines saw only the title.
This reads the pictures with OCR (RapidOCR, runs on this machine, free) and stores the text in `papers.content_text`; the paper
page already shows it and the site search indexes it.

It runs locally, not on Render (the models are large and OCR is slow):  pip install rapidocr onnxruntime
Hindi uses the Devanagari model, English the English model; the better of the two on the first page is used for the paper.
Scripts neither model reads (Odia, Bengali, ...) come out as garbage, so nothing is saved unless the text passes a quality check.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import ROOT
from app.db.models import CONTENT_TEXT_LIMIT, Exam, File, Paper, RightsStatus
from app.services.queries import visible_papers
from app.services.storage import get_storage

log = logging.getLogger(__name__)

THIN_CHARS = 200  # a paper with less text than this is "scanned" (same limit as the old SEO check)
MIN_GOOD_TOKENS = 25  # fewer readable words than this and the result is not worth saving
MAX_CHARS = 6000
ZOOM = 2.0  # page picture scale: sharp enough for small print, still quick
SKIPPED_FILE = ROOT / "data" / "ocr_skipped.json"

OUR_NAME = re.compile(r"notes\s*&?\s*papers|notesandpapers|dpdns\.org|notesandpapers\.in", re.I)
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
LATIN_WORD = re.compile(r"^(?:[A-Z][a-z]+|[a-z]+|[A-Z]+)$")
ORDINAL = re.compile(r"^\d+(?:st|nd|rd|th|ST|ND|RD|TH)$")
STRIP = "()[]{}.,;:?!|-–—\"'’‘“”"


# Sequences that cannot occur in a Devanagari word: the model produces them when it is guessing at a script it cannot read.
_BAD_DEVANAGARI = re.compile(
    r"^[ऀ-ःऺ-ॏ]"  # starts with a vowel sign, virama or anusvara
    r"|्[ा-ौ]"  # virama followed by a vowel sign
    r"|[ा-ौ]{2}"  # two vowel signs in a row
    r"|(.)"  # the same letter three times
    r"|[A-Za-z0-9]"  # Latin letters or digits inside a Devanagari word
)


def _devanagari_ok(t: str) -> bool:
    return len(DEVANAGARI.findall(t)) / len(t) >= 0.7 and not _BAD_DEVANAGARI.search(t)


def _token_ok(token: str) -> bool | None:
    """True: reads like a real word. False: looks like OCR garbage. None: not a word (number, symbol), ignored."""
    t = token.strip(STRIP)
    if len(t) < 3:
        return None
    if DEVANAGARI.search(t):
        return _devanagari_ok(t)
    if t.isascii() and t.isalpha():
        if not LATIN_WORD.match(t):
            return False
        return not (t.isupper() and not re.search("[AEIOUaeiou]", t))
    if t.isascii() and t.isalnum() and not t.isdigit():
        return bool(ORDINAL.match(t))  # letters mixed with digits ("P3c") are garbage, except "11th"
    return False if t.isalpha() else None  # letters of some other script: the models cannot read those


def _line_stats(line: str) -> tuple[int, int]:
    verdicts = [v for v in map(_token_ok, line.split()) if v is not None]
    return sum(verdicts), len(verdicts)


def clean_ocr_text(raw: str) -> tuple[str, int]:
    """Keep only the lines that read like real text. Returns (text, number of readable words)."""
    kept: list[str] = []
    good_words = 0
    for line in raw.splitlines():
        line = re.sub(r"\s+", " ", line).strip(" |")
        if not line or OUR_NAME.search(line):
            continue
        good, total = _line_stats(line)
        if good >= 2 and good / total >= 0.6:
            kept.append(line)
            good_words += good
    return "\n".join(kept)[:MAX_CHARS], good_words


def _engines():
    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

    common = {"Rec.model_type": ModelType.MOBILE, "Global.log_level": "warning"}
    return {
        "hi": RapidOCR(params={**common, "Rec.lang_type": LangRec.DEVANAGARI, "Rec.ocr_version": OCRVersion.PPOCRV5}),
        "en": RapidOCR(params={**common, "Rec.lang_type": LangRec.EN, "Rec.ocr_version": OCRVersion.PPOCRV4}),
    }


def _read_page(engine, page) -> str:
    import pymupdf

    png = page.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM)).tobytes("png")
    result = engine(png)
    return "\n".join(result.txts) if result is not None and result.txts else ""


def ocr_pdf(engines: dict, pdf: bytes, max_pages: int) -> tuple[str, int, str]:
    """(clean text, readable words, model used). Blocking: call it in a thread."""
    import pymupdf

    doc = pymupdf.open(stream=pdf, filetype="pdf")
    pages = [doc[i] for i in range(min(len(doc), max_pages))]
    if not pages:
        return "", 0, ""
    # The first page decides which model reads this paper.
    first = {name: _read_page(eng, pages[0]) for name, eng in engines.items()}
    scored = {name: clean_ocr_text(text) for name, text in first.items()}
    best = max(scored, key=lambda n: scored[n][1])
    texts = [first[best]] + [_read_page(engines[best], p) for p in pages[1:]]
    text, words = clean_ocr_text("\n\n".join(texts))
    return text, words, best


def _load_skipped() -> dict[str, str]:
    try:
        return json.loads(SKIPPED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_skipped(skipped: dict[str, str]) -> None:
    SKIPPED_FILE.parent.mkdir(parents=True, exist_ok=True)
    SKIPPED_FILE.write_text(json.dumps(skipped, indent=1), encoding="utf-8")


async def ocr_scanned_papers(
    session: AsyncSession,
    *,
    limit: int | None = None,
    max_pages: int = 6,
    exam: str | None = None,
    dry_run: bool = False,
    retry_skipped: bool = False,
    progress: Callable[[str], None] = print,
) -> dict:
    stmt = (
        select(Paper.id, Paper.slug, File.id, File.sha256, File.r2_key)
        .select_from(Paper)
        .join(File, Paper.file_id == File.id)
        .where(visible_papers(), func.coalesce(func.length(Paper.content_text), 0) < THIN_CHARS)
        .where(Paper.rights_status != RightsStatus.link_only)
        .order_by(Paper.published_at.desc().nulls_last())
    )
    if exam:
        stmt = stmt.join(Exam, Paper.exam_id == Exam.id).where(Exam.slug == exam)
    rows = (await session.execute(stmt)).all()
    skipped = _load_skipped()
    if not retry_skipped:
        rows = [r for r in rows if r.sha256 not in skipped]
    if limit:
        rows = rows[:limit]

    result = {"scanned papers found": len(rows), "would save" if dry_run else "text saved": 0, "no readable text": 0, "failed": 0}
    if not rows:
        return result
    engines = _engines()
    storage = get_storage()
    for i, (paper_id, slug, file_id, sha, key) in enumerate(rows, 1):
        try:
            pdf = await asyncio.to_thread(storage.get, key)
            text, words, model = await asyncio.to_thread(ocr_pdf, engines, pdf, max_pages)
        except Exception as e:  # one bad file must not stop the batch
            log.warning("ocr failed for %s: %s", slug, e)
            result["failed"] += 1
            progress(f"[{i}/{len(rows)}] FAILED {slug}: {e}")
            continue
        if len(text) < THIN_CHARS or words < MIN_GOOD_TOKENS:
            result["no readable text"] += 1
            skipped[sha] = f"{slug}: {words} readable words"
            if not dry_run:
                _save_skipped(skipped)
            progress(f"[{i}/{len(rows)}] nothing readable ({words} words) {slug}")
            continue
        if dry_run:
            progress(f"[{i}/{len(rows)}] {slug} [{model}] {words} words: {text[:140]!r}")
        else:
            await session.execute(update(Paper).where(Paper.id == paper_id).values(content_text=text[:CONTENT_TEXT_LIMIT]))
            await session.execute(update(File).where(File.id == file_id).values(text_extracted=True))
            await session.commit()
            progress(f"[{i}/{len(rows)}] saved {slug} [{model}] {words} words")
        result["would save" if dry_run else "text saved"] += 1
    return result
