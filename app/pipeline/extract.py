"""Stage 7: text + page count + thumbnail from PDF bytes.

pdfplumber first; if a page yields fewer than 50 characters on average the PDF is a scan, so fall back to
OCR (Tesseract `eng+hin` via pdf2image). OCR needs the poppler and tesseract binaries, which exist on the
GitHub Actions runner (installed in the workflow) but not on Render, so everything degrades to "" / None.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

MAX_TEXT_PAGES = 30
MIN_CHARS_PER_PAGE = 50
MAX_TEXT_CHARS = 200_000


@dataclass
class Extracted:
    text: str
    pages: int
    used_ocr: bool


def clean_text(text: str) -> str:
    # PostgreSQL text columns cannot store NUL bytes.
    return "\n".join(line.rstrip() for line in text.replace("\x00", "").splitlines()).strip()[:MAX_TEXT_CHARS]


def page_count(data: bytes) -> int | None:
    try:
        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception as e:  # noqa: BLE001 - corrupt PDFs must not crash a run
        log.warning("pypdf could not read PDF: %s", e)
        return None


def _plumber_text(data: bytes) -> tuple[str, int]:
    import pdfplumber

    chunks: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        total = len(pdf.pages)
        for page in pdf.pages[:MAX_TEXT_PAGES]:
            chunks.append(page.extract_text() or "")
    return "\n\n".join(chunks), total


def _ocr_text(data: bytes, pages: int) -> str:
    try:
        import pytesseract
        from pdf2image import convert_from_bytes

        images = convert_from_bytes(data, dpi=150, first_page=1, last_page=min(pages or 1, 10))
        return "\n\n".join(pytesseract.image_to_string(img, lang="eng+hin") for img in images)
    except Exception as e:  # noqa: BLE001 - missing binaries, bad scan, etc.
        log.info("OCR unavailable or failed: %s", e)
        return ""


def extract(data: bytes, *, allow_ocr: bool = True) -> Extracted:
    text, pages, used_ocr = "", 0, False
    try:
        text, pages = _plumber_text(data)
    except Exception as e:  # noqa: BLE001
        log.warning("pdfplumber failed: %s", e)
        pages = page_count(data) or 0
    read_pages = max(1, min(pages, MAX_TEXT_PAGES))
    if allow_ocr and len(text.strip()) / read_pages < MIN_CHARS_PER_PAGE:
        ocr = _ocr_text(data, pages)
        if len(ocr.strip()) > len(text.strip()):
            text, used_ocr = ocr, True
    return Extracted(clean_text(text), pages, used_ocr)


def thumbnail(data: bytes, width: int = 400) -> bytes | None:
    """WebP of page 1, or None when poppler is not installed."""
    try:
        from pdf2image import convert_from_bytes

        img = convert_from_bytes(data, dpi=72, first_page=1, last_page=1)[0]
        ratio = width / img.width
        img = img.resize((width, max(1, int(img.height * ratio))))
        out = io.BytesIO()
        img.save(out, format="WEBP", quality=70)
        return out.getvalue()
    except Exception as e:  # noqa: BLE001
        log.info("thumbnail skipped: %s", e)
        return None
