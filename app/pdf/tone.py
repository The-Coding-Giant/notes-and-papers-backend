"""Remove a big diagonal watermark that is baked into a low-bit scan as one flat grey tone.

Some scans (2-bit grey: black, dark grey, light grey, white) carry a large slanted site name painted in a single
light-grey tone, with the page text drawn over it. A rectangle cannot remove that without erasing the text under it,
so the mark is removed pixel by pixel: only that one tone, only inside the thick strokes of a large slanted shape.
Thin text edges share the tone but are far thinner than the mark's strokes, so they are left alone.

Deliberately conservative: a page is only touched when the shape is long, slanted and made of thick strokes.
"""

from __future__ import annotations

import logging

import numpy as np
import pymupdf

try:
    import cv2
except ImportError:  # same optional dependency as the picture matching
    cv2 = None

log = logging.getLogger(__name__)

MIN_STROKE = 3  # px: the mark's strokes are thicker than this; text edges are 1 to 2 px
MIN_LENGTH = 0.28  # the mark spans at least this share of the page width
MIN_ANGLE, MAX_ANGLE = 12.0, 65.0  # slanted, not horizontal and not vertical
MIN_ASPECT = 2.5


def available() -> bool:
    return cv2 is not None


def _tone(levels: np.ndarray) -> int | None:
    """The light-grey tone of a 4-level image (the tone just below white)."""
    values = np.unique(levels)
    if len(values) != 4:
        return None
    return int(values[2])


def _mark_pixels(img: np.ndarray, tone: int) -> np.ndarray | None:
    """Boolean mask of the mark's pixels, or None when there is no such mark on this page."""
    h, w = img.shape
    flat = (img == tone).astype(np.uint8)
    core = cv2.erode(flat, np.ones((MIN_STROKE, MIN_STROKE), np.uint8))
    if core.sum() < 0.0004 * h * w:
        return None
    # Join the letters of the word into one shape, then look at its overall form.
    k = max(15, int(w * 0.03)) | 1
    joined = cv2.dilate(core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    out = np.zeros((h, w), np.uint8)
    found = False
    for i in range(1, count):
        shape = (labels == i) & (core > 0)
        if shape.sum() < 0.0004 * h * w:
            continue
        ys, xs = np.nonzero(shape)
        pts = np.column_stack([xs, ys]).astype(np.float32)
        (_, _), (rw, rh), angle = cv2.minAreaRect(pts)
        long_side, short_side = max(rw, rh), max(1.0, min(rw, rh))
        if rw < rh:
            angle += 90.0
        angle = abs(((angle + 90.0) % 180.0) - 90.0)  # 0 = horizontal, 90 = vertical
        if long_side < MIN_LENGTH * w or long_side / short_side < MIN_ASPECT:
            continue
        if not MIN_ANGLE <= angle <= MAX_ANGLE:
            continue
        out[shape] = 1
        found = True
    if not found:
        return None
    # Grow the cores back to the full strokes (erosion shrank them) without reaching far into the text.
    grown = cv2.dilate(out, np.ones((MIN_STROKE, MIN_STROKE), np.uint8))
    return (grown > 0) & (flat > 0)


def remove_tone_marks(doc: pymupdf.Document, page: pymupdf.Page, seen_xrefs: set[int] | None = None) -> int:
    """Clear a flat-tone diagonal mark from the page's scan. Returns the number of images changed."""
    if cv2 is None:
        return 0
    changed = 0
    for info in page.get_images(full=True):
        xref, bpc, cs = info[0], info[4], info[5]
        if seen_xrefs is not None:
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)
        if bpc > 2 or cs != "DeviceGray":
            continue
        try:
            pm = pymupdf.Pixmap(doc, xref)
            if pm.n != 1:
                continue
            img = np.frombuffer(pm.samples, np.uint8).reshape(pm.h, pm.w).copy()
            tone = _tone(img)
            if tone is None:
                continue
            mark = _mark_pixels(img, tone)
            if mark is None:
                continue
            img[mark] = 255
            clean = pymupdf.Pixmap(pymupdf.csGRAY, pm.w, pm.h, img.tobytes(), False)
            page.replace_image(xref, pixmap=clean)
            changed += 1
        except Exception:  # noqa: BLE001 - a scan we cannot read is left as it is
            log.warning("tone-mark removal skipped for image %s", xref, exc_info=True)
    return changed
