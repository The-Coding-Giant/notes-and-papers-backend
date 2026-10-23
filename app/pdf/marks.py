"""Remove copies of a known watermark wherever they sit on a scanned page, even in the middle of the text.

Edge watermarks are found by position and read by OCR (see watermark.py). Many scans also carry the same mark a few
times inside the page body. Those are found here by template matching: a small image of the mark (a "template") is
slid over the page and every place where it matches is whited out.

Templates come from two folders:
* app/pdf/marks/*.png   shipped with the code (for example the inline "rtuonline.com")
* data/marks/*.png      learned automatically: every time an edge watermark is read as a website address, its picture is
                        saved here, so its copies inside the page body are removed from then on.
Add one by hand: python -m app.cli learn-mark --pdf FILE --page N --rect x0,y0,x1,y1 --name something
All templates are grayscale crops rendered at DPI (below).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import numpy as np
import pymupdf

from app.core.config import ROOT

log = logging.getLogger(__name__)
DPI = 200
SHIPPED = Path(__file__).parent / "marks"
LEARNED = ROOT / "data" / "marks"
THRESHOLD = 0.48  # normalised correlation: 1.0 is identical; weaker matches (a mark partly covered by text) must also read as a web address
SURE = 0.75  # at or above this a match is accepted as is; between THRESHOLD and SURE the caller must confirm it
MATCH_DPI = 200  # thin text strokes need the full-resolution page for a reliable match
# The same mark is printed at slightly different sizes on different scans, and the match peak is sharp, so short marks are
# tried at many sizes and long ones (cheaper to get right, dearer to match) at a few.
FINE_SCALES = (0.8, 0.85, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15)
COARSE_SCALES = (0.85, 1.0, 1.15)
SHORT_MARK_PT = 130
LEARN_MAX = 6  # learned templates kept; every one costs matching time on every scanned page
SAME_MARK = 0.82  # two crops this similar are the same watermark (OCR may spell it differently)

try:
    import cv2
except ImportError:  # the feature switches itself off
    cv2 = None

_cache: dict[str, tuple[float, np.ndarray]] = {}


def available() -> bool:
    return cv2 is not None


def slug(text: str) -> str:
    s = re.sub(r"^https?:/*", "", text.strip().lower())
    s = re.sub(r"^www\.", "", s)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or "mark"


def load_templates() -> list[tuple[str, np.ndarray]]:
    if cv2 is None:
        return []
    out = []
    for folder in (SHIPPED, LEARNED):
        if not folder.exists():
            continue
        for f in sorted(folder.glob("*.png")):
            mtime = f.stat().st_mtime
            hit = _cache.get(str(f))
            if hit is None or hit[0] != mtime:
                img = cv2.imdecode(np.fromfile(str(f), np.uint8), cv2.IMREAD_GRAYSCALE)
                if img is None:
                    continue
                _cache[str(f)] = (mtime, img)
            out.append((f.stem, _cache[str(f)][1]))
    return out


def crop_gray(page: pymupdf.Page, rect: pymupdf.Rect) -> np.ndarray:
    pm = page.get_pixmap(dpi=DPI, clip=rect, colorspace=pymupdf.csGRAY)
    return np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width).copy()


def tight(img: np.ndarray, pad: int = 2) -> np.ndarray:
    """Crop to the ink so the template carries no empty border."""
    ink = img < 170
    if not ink.any():
        return img
    ys, xs = np.where(ink)
    return img[max(0, ys.min() - pad) : ys.max() + pad + 1, max(0, xs.min() - pad) : xs.max() + pad + 1]


def _same_picture(a: np.ndarray, b: np.ndarray) -> bool:
    """True when two crops show the same watermark (compared at one common size)."""
    if abs(a.shape[1] / a.shape[0] - b.shape[1] / b.shape[0]) > 0.25 * (a.shape[1] / a.shape[0]):
        return False
    size = (160, max(8, round(160 * a.shape[0] / a.shape[1])))
    x = cv2.resize(a, size, interpolation=cv2.INTER_AREA).astype(np.float32)
    y = cv2.resize(b, size, interpolation=cv2.INTER_AREA).astype(np.float32)
    x -= x.mean()
    y -= y.mean()
    denom = float(np.linalg.norm(x) * np.linalg.norm(y))
    return denom > 0 and float((x * y).sum() / denom) >= SAME_MARK


def save_template(name: str, img: np.ndarray, folder: Path = LEARNED) -> bool:
    """Store a template unless one with this name, or one that looks the same, exists. Returns True when written."""
    if cv2 is None:
        return False
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.png"
    if path.exists() or (SHIPPED / f"{name}.png").exists():
        return False
    img = tight(img)
    if img.shape[0] < 8 or img.shape[1] < 30:
        return False
    existing = load_templates()
    if folder == LEARNED and sum(1 for f in LEARNED.glob("*.png")) >= LEARN_MAX:
        return False
    if any(_same_picture(img, t) for _n, t in existing):
        return False
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(str(path))
    return bool(ok)


def find_marks(
    page: pymupdf.Page, templates: list[tuple[str, np.ndarray]] | None = None, max_hits: int = 12
) -> list[tuple[pymupdf.Rect, float]]:
    """(rectangle in page points, match score) for every place where a template matches on this page."""
    if cv2 is None:
        return []
    templates = load_templates() if templates is None else templates
    if not templates:
        return []
    pm = page.get_pixmap(dpi=MATCH_DPI, colorspace=pymupdf.csGRAY)
    arr = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width)
    half_arr = cv2.resize(arr, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    px_full = MATCH_DPI / 72.0
    hits: list[tuple[pymupdf.Rect, float]] = []
    for _name, tpl in templates:
        short = tpl.shape[1] / (DPI / 72.0) <= SHORT_MARK_PT
        # Short marks need the full-resolution page (thin strokes); long ones match fine on a half-size page.
        img, f = (arr, 1.0) if short else (half_arr, 0.5)
        px = px_full * f
        for sc in FINE_SCALES if short else COARSE_SCALES:
            t = cv2.resize(tpl, None, fx=(DPI / MATCH_DPI) * f * sc, fy=(DPI / MATCH_DPI) * f * sc, interpolation=cv2.INTER_AREA)
            th, tw = t.shape
            if th >= img.shape[0] or tw >= img.shape[1] or t.std() < 5:
                continue
            res = cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED)
            for _ in range(max_hits):
                _, best, _, loc = cv2.minMaxLoc(res)
                if best < THRESHOLD:
                    break
                x, y = loc
                hits.append((pymupdf.Rect(x / px, y / px, (x + tw) / px, (y + th) / px), float(best)))
                res[max(0, y - th) : y + th, max(0, x - tw) : x + tw] = -1  # do not report the same spot twice
    # drop duplicates found by several scales / templates
    unique: list[tuple[pymupdf.Rect, float]] = []
    for r, score in sorted(hits, key=lambda h: -h[1]):
        if not any((r & u).get_area() > 0.5 * min(r.get_area(), u.get_area()) for u, _ in unique):
            unique.append((r, score))
    return unique
