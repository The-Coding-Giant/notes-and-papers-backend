"""Turn a source PDF into a Notes & Papers PDF: watermark replaced, front cover first, back cover last."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import pymupdf

from app.core.config import ROOT, Settings
from app.pdf.watermark import WatermarkConfig, replace_watermarks

log = logging.getLogger(__name__)


class BrandError(Exception):
    pass


@dataclass
class BrandResult:
    data: bytes
    pages_before: int
    pages_after: int
    watermarks_replaced: int
    pages_text: int
    pages_raster: int
    pages_without_watermark: int
    footer_pages: int = 0
    inline_removed: int = 0
    footers_added: int = 0
    pages_extended: int = 0
    covers_inside: bool = True  # False: the covers are added when the file is served (see add_covers)
    warnings: list[str] = field(default_factory=list)


def _path(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else ROOT / path


COVER_PX = 900  # pixel width the covers are rendered at: sharp on screen and print, small in the file
COVER_QUALITY = 70


@lru_cache(maxsize=8)
def _cover_image(path: str, mtime: float) -> tuple[bytes, float, float, tuple[tuple[str, tuple[float, float, float, float]], ...]]:
    """Render a cover page once to a small JPEG (the supplied covers are 3 MB each; copying them into every paper
    would make each file 6 MB larger). Returns (jpeg, page width, page height, ((uri, rect), ...))."""
    with pymupdf.open(path) as cover:
        page = cover[0]
        zoom = COVER_PX / page.rect.width
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        jpeg = pix.tobytes("jpg", jpg_quality=COVER_QUALITY)
        links = tuple(
            (str(link["uri"]), tuple(link["from"]))
            for link in page.get_links()
            if link.get("kind") == pymupdf.LINK_URI and link.get("uri")
        )
        return jpeg, page.rect.width, page.rect.height, links


def _render(cover: pymupdf.Document) -> tuple[bytes, float, float, tuple]:
    page = cover[0]
    zoom = COVER_PX / page.rect.width
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    links = tuple(
        (str(link["uri"]), tuple(link["from"]))
        for link in page.get_links()
        if link.get("kind") == pymupdf.LINK_URI and link.get("uri")
    )
    return pix.tobytes("jpg", jpg_quality=COVER_QUALITY), page.rect.width, page.rect.height, links


@lru_cache(maxsize=8)
def cover_image_from_bytes(pdf: bytes) -> tuple[bytes, float, float, tuple]:
    """Same as _cover_image, for a cover PDF an admin uploaded (kept in storage). Cached per uploaded file."""
    with pymupdf.open(stream=pdf, filetype="pdf") as cover:
        return _render(cover)


def _add_cover(out: pymupdf.Document, cover: Path | bytes, width: float, *, at: int) -> None:
    """Insert a cover page scaled to `width`, keeping its proportions and its clickable links."""
    if isinstance(cover, bytes):
        jpeg, cw, ch, links = cover_image_from_bytes(cover)
    else:
        jpeg, cw, ch, links = _cover_image(str(cover), cover.stat().st_mtime)
    sx = width / cw
    page = out.new_page(pno=at, width=width, height=ch * sx)
    page.insert_image(page.rect, stream=jpeg)
    for uri, (x0, y0, x1, y1) in links:
        try:
            page.insert_link({"kind": pymupdf.LINK_URI, "uri": uri, "from": pymupdf.Rect(x0 * sx, y0 * sx, x1 * sx, y1 * sx)})
        except Exception:  # noqa: BLE001
            pass


def _set_metadata(doc: pymupdf.Document, meta: dict) -> None:
    """Some PDFs have no Info dictionary at all; create an empty one first, and never fail a paper over metadata."""
    try:
        doc.set_metadata(meta)
    except Exception:  # noqa: BLE001 - PyMuPDF raises a bare FzError here
        try:
            xref = doc.get_new_xref()
            doc.update_object(xref, "<<>>")
            doc.xref_set_key(-1, "Info", f"{xref} 0 R")
            doc.set_metadata(meta)
        except Exception:  # noqa: BLE001
            log.warning("could not write PDF metadata")


def add_covers(data: bytes, s: Settings, front_pdf: bytes | None = None, back_pdf: bytes | None = None) -> bytes:
    """Put the front and back cover pages around a stored paper (files branded with covers_at_download).
    `front_pdf` / `back_pdf` are covers an admin uploaded; without them the shipped files are used."""
    front, back = front_pdf or _path(s.cover_front_path), back_pdf or _path(s.cover_back_path)
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        width = min(max(doc[0].rect.width, 400.0), 900.0)
        _add_cover(doc, front, width, at=0)
        _add_cover(doc, back, width, at=doc.page_count)
        return doc.tobytes(garbage=3, deflate=True)


def brand_pdf(original: bytes, s: Settings, *, title: str | None = None, trust_known_geometry: bool = False,
              log: Callable[[str], None] = lambda _: None) -> BrandResult:
    if not s.brand_link_url.strip():
        raise BrandError("BRAND_LINK_URL is not set in .env")
    front, back = _path(s.cover_front_path), _path(s.cover_back_path)
    for p in (front, back):
        if not p.exists():
            raise BrandError(f"cover page not found: {p}")

    try:
        doc = pymupdf.open(stream=original, filetype="pdf")
    except Exception as e:  # noqa: BLE001 - PyMuPDF raises several types for broken files
        raise BrandError(f"not a readable PDF: {e}") from e

    try:
        if doc.needs_pass and not doc.authenticate(""):
            raise BrandError("PDF is password protected")
        if doc.page_count == 0:
            raise BrandError("PDF has no pages")
        pages_before = doc.page_count
        width = min(max(doc[0].rect.width, 400.0), 900.0)

        cfg = WatermarkConfig(s.find_texts, s.brand_footer_text, s.brand_link_url, raster_fallback=s.brand_remove_any_watermark,
                              trust_known_geometry=trust_known_geometry)
        try:
            wm = replace_watermarks(doc, cfg, log)
        except Exception as e:
            raise BrandError(f"watermark processing failed (corrupted PDF): {e}") from e

        if wm.footers_added == 0 and pages_before > 0:
            raise BrandError(f"footer missing on all {pages_before} pages")
        warnings: list[str] = []
        if wm.replaced == 0:
            warnings.append("no source watermark found (footer added)")
        elif wm.pages_missing:
            warnings.append(f"source watermark not found on {wm.pages_missing} of {pages_before} pages (footer added)")
        if wm.pages_extended:
            warnings.append(f"{wm.pages_extended} page(s) got a clean strip at the bottom for the footer")

        covers_inside = not s.covers_at_download
        if covers_inside:
            _add_cover(doc, front, width, at=0)
            _add_cover(doc, back, width, at=doc.page_count)

        try:
            meta = {k: v for k, v in (doc.metadata or {}).items() if v}
        except Exception:  # noqa: BLE001
            meta = {}
        meta.update(
            title=title or meta.get("title") or "",
            author=s.brand_text,
            creator=s.brand_text,
            producer=s.brand_text,
            subject=f"Previous year question paper, {s.brand_text}",
        )
        _set_metadata(doc, meta)

        def save() -> bytes:
            try:
                return doc.tobytes(garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True)
            except Exception:  # noqa: BLE001 - clean=True fails on malformed dictionary references
                try:
                    return doc.tobytes(garbage=3, deflate=True, deflate_images=True, deflate_fonts=True)
                except Exception:  # noqa: BLE001
                    return doc.tobytes()

        data = save()
        if len(data) > s.max_pdf_bytes:
            # Too big: downsample the scans a little and try again.
            try:
                doc.rewrite_images(dpi_threshold=170, dpi_target=130, quality=70)
                data = save()
                warnings.append("images were compressed to fit the size limit")
            except Exception as e:  # noqa: BLE001
                warnings.append(f"could not compress images: {e}")
        pages_after = doc.page_count
    finally:
        doc.close()
    if len(data) > s.max_pdf_bytes:
        raise BrandError(f"branded file is {len(data) / 1048576:.1f} MB, limit is {s.max_pdf_mb} MB")

    # Re-open what we are going to store: it must be a valid PDF with the covers in place (when they are stored in it).
    expected = pages_before + (2 if covers_inside else 0)
    with pymupdf.open(stream=data, filetype="pdf") as check:
        if check.page_count != expected:
            raise BrandError(f"page count mismatch after branding ({check.page_count} != {expected})")
    return BrandResult(
        data=data, pages_before=pages_before, pages_after=pages_after, watermarks_replaced=wm.replaced,
        pages_text=wm.pages_text, pages_raster=wm.pages_raster, pages_without_watermark=wm.pages_missing,
        footer_pages=wm.footer_pages, inline_removed=wm.inline_removed, footers_added=wm.footers_added, pages_extended=wm.pages_extended,
        covers_inside=covers_inside, warnings=warnings,
    )
