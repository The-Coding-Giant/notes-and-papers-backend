"""Replace a source site's watermark with our own linked text.

Ported from "pdfs changer function/watermark_tool.py" and tightened (see docs/PDF-BRANDING.md for the review):
* works on an open document, so the caller serialises the PDF once;
* several watermark strings can be searched (uoronline.com, pyqonline.com);
* the raster fallback (watermark baked into a scanned page) is opt-in per source and refuses to run on a page that
  has real text near the spot, so it can never white-out content. uoronline scans carry the mark four times (top, left
  and right margins are removed, the bottom line becomes our linked footer text);
* sizes scale with the page width, nothing is hard-coded for one paper size.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pymupdf

from app.pdf import marks as mark_templates
from app.pdf import tone


@dataclass
class WatermarkConfig:
    find_texts: list[str]
    new_text: str
    link_url: str
    opacity: float | None = None  # None = keep the original watermark's opacity
    raster_fallback: bool = True  # also find watermarks baked into scanned pages (edge bands), any site
    trust_known_geometry: bool = False  # accept the uoronline mark by its size alone (only for uoronline files)


@dataclass
class WatermarkResult:
    replaced: int = 0
    pages_text: int = 0
    pages_raster: int = 0
    pages_missing: int = 0  # pages where no source watermark was found (the footer is still added)
    footers_added: int = 0  # footer added at the bottom of a page that had no source watermark
    body_removed: int = 0  # web-address lines found anywhere on a scanned page and removed
    promo_removed: int = 0  # whatsapp / paytm advertisement blocks removed
    tone_removed: int = 0  # slanted flat-tone marks cleared from a low-bit scan
    inline_removed: int = 0  # copies of a known watermark removed from inside the page body
    pages_extended: int = 0  # pages that got a 30 pt strip at the bottom because the content reached the edge
    footer_pages: int = 0  # pages that carry the footer when finished (must equal the page count)
    notes: list[str] = field(default_factory=list)


# A web address inside a line of real text (digital PDFs): removed on its own, the words around it stay.
_INLINE_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>\"')\]]+|\b[a-z0-9][a-z0-9-]{2,}(?:\.[a-z0-9-]+)*\.(?:com|in|org|net|co|info|online|edu|io|me|xyz|site|blog)\b(?:/[^\s<>\"')\]]*)?",
    re.I,
)
_URL_LINE = re.compile(r"^\s*(https?://)?(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.(com|in|org|net|co|info|edu)(/\S*)?\s*$", re.I)


def _find_matches(page: pymupdf.Page, targets: list[str]):
    """Character-level search (case-insensitive) so horizontal and rotated watermarks are both found."""
    matches = []
    try:
        raw = page.get_text("rawdict")
    except Exception:
        return []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            chars = [(ch, span) for span in line["spans"] for ch in span.get("chars", [])]
            text = "".join(c["c"] for c, _ in chars).lower()
            if chars and _URL_LINE.match(text):  # a line that is nothing but a web address, whatever site it names
                matches.append({"chars": [c for c, _ in chars], "span": chars[0][1], "dir": line["dir"]})
                continue
            for m in _INLINE_URL.finditer(text):
                seg = chars[m.start() : m.end()]
                if seg:
                    matches.append({"chars": [c for c, _ in seg], "span": seg[0][1], "dir": line["dir"]})
            for target in targets:
                t = target.lower()
                start = 0
                while (i := text.find(t, start)) >= 0:
                    seg = chars[i : i + len(t)]
                    matches.append({"chars": [c for c, _ in seg], "span": seg[0][1], "dir": line["dir"]})
                    start = i + len(t)
    return matches


def _shrink(rect: pymupdf.Rect, f: float = 0.25) -> pymupdf.Rect:
    """Shrink a character box so redaction never touches neighbouring text."""
    w, h = rect.width, rect.height
    return pymupdf.Rect(rect.x0 + w * f, rect.y0 + h * f, rect.x1 - w * f, rect.y1 - h * f)


def _runs(mask: np.ndarray, gap: int) -> list[list[int]]:
    """Consecutive indices where `mask` is true (allowing gaps of `gap`) as [first, last] pairs."""
    runs: list[list[int]] = []
    for i in np.where(mask)[0]:
        if runs and i - runs[-1][1] <= gap:
            runs[-1][1] = int(i)
        else:
            runs.append([int(i), int(i)])
    return runs


# Outer bands of the page where scanned papers carry their source site's watermark, as fractions of the page:
# (name, x0, y0, x1, y1, vertical). Real content almost never sits this close to the edge.
_BANDS = (
    ("top", 0.00, 0.00, 1.00, 0.06, False),
    ("bottom", 0.00, 0.92, 1.00, 1.00, False),
    ("left", 0.00, 0.12, 0.06, 0.88, True),
    ("right", 0.94, 0.12, 1.00, 0.88, True),
)

# What a website address looks like once read back from the image.
_TLDS = r"(?:com|in|org|net|co|info|edu|gov|online|io|me|xyz|site|blog|app|biz)"
# "www." / "http", or a domain name of 3+ characters before the ending: "rtuonline.com" counts, "B.Com" (a degree) does not.
_URL_LIKE = re.compile(r"(www\s?\.|https?\s?:|[a-z0-9-]{3,}\s?\.\s?" + _TLDS + r"\b)", re.I)

_ocr = None
_ocr_failed = False
_CONFIRMED: list[tuple[str, np.ndarray]] = []  # (band group, picture) of every mark already read as a web address


def _get_ocr():
    """The text recogniser (RapidOCR, small ONNX models, no system install needed). None when it is not installed."""
    global _ocr, _ocr_failed
    if _ocr is None and not _ocr_failed:
        try:
            from rapidocr_onnxruntime import RapidOCR

            _ocr = RapidOCR()
        except Exception:  # noqa: BLE001 - missing package or model: fall back to geometry only
            _ocr_failed = True
    return _ocr


def ocr_available() -> bool:
    return _get_ocr() is not None


RETRY_BELOW = 0.6


def _read_urls(engine, items: list[tuple[np.ndarray, tuple[int, ...]]]) -> list[bool]:
    """Read many crops at once (the recogniser is much faster on a batch). Each item is (image, turns to try in order);
    a crop is tried the next way round only when it was read with low confidence and was not an address."""
    result = [False] * len(items)
    pending = list(range(len(items)))
    for stage in range(2):
        idx = [i for i in pending if stage < len(items[i][1])]
        if not idx:
            break
        imgs = [np.ascontiguousarray(np.rot90(items[i][0], items[i][1][stage])) if items[i][1][stage] else items[i][0] for i in idx]
        try:
            rows, _ = engine.text_recognizer(imgs)
        except Exception:  # noqa: BLE001
            break
        pending = []
        for i, (text, score) in zip(idx, rows, strict=False):
            if float(score) >= 0.5 and _URL_LIKE.search(str(text)):
                result[i] = True
            elif float(score) < RETRY_BELOW:
                pending.append(i)
    return result


def _read_url(engine, img: np.ndarray, rotations: tuple[int, ...]) -> bool:
    """True when the text in `img` (tried at each quarter turn) reads as a web address."""
    for turn in rotations:
        im = np.ascontiguousarray(np.rot90(img, turn)) if turn else img
        try:
            # The recogniser alone: the full pipeline would also search the crop for text and its angle first (30x slower).
            rows, _ = engine.text_recognizer([im])
        except Exception:  # noqa: BLE001
            return False
        best = 0.0
        for text, score in rows or []:
            best = max(best, float(score))
            if float(score) >= 0.5 and _URL_LIKE.search(str(text)):
                return True
        if best >= RETRY_BELOW:  # read with confidence and it is not an address: no need to try it turned round
            return False
    return False


def _reads_as_url(page: pymupdf.Page, rect: pymupdf.Rect, vertical: bool) -> bool:
    """Read the text inside `rect` and say whether it is a website address (any site, not only the ones we know)."""
    engine = _get_ocr()
    if engine is None:
        return False
    pad = pymupdf.Rect(rect.x0 - 2, rect.y0 - 2, rect.x1 + 2, rect.y1 + 2) & page.rect
    pm = page.get_pixmap(dpi=200, clip=pad, colorspace=pymupdf.csRGB)
    img = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3)
    # Sideways text reads one way or the other; ordinary text may also be upside down.
    return _read_url(engine, img, (1, -1) if vertical else (0, 2))


# Advertisement / contact blocks that scanned papers carry (any site, any wording): "Whatsapp @ 9300930012 / Your old paper &
# get 10/- / Paytm or Google Pay", "Join our Telegram channel", "Download more papers from www...". Lines are found by OCR; a
# line counts as promotional when it holds a phone number, a messaging or payment app, a web address, an e-mail address or
# a typical call to action. Lines the recogniser cannot read well (the Hindi line of the block) that sit next to such a line
# belong to the same block and go with it.
_PROMO_LINE = re.compile(
    r"[6-9]\d{9}|whats\s*app|telegram|t\.me/|instagram|youtube|facebook|paytm|google\s*pay|gpay|phone\s*pe|"
    r"old\s*paper|send\s+(your|us)|get\s*(rs\.?\s*)?\d+\s*/-|join\s+(us|our)|follow\s+us|subscribe|"
    r"download\s+(more|free|from|all)|visit\s+(us|our|www)|www\.|https?:|[a-z0-9-]+\.(com|in|org|net|co|info|online)|"
    r"[\w.]+@[\w-]+\.\w+",
    re.I,
)


def _find_promo_blocks(page: pymupdf.Page, dpi: int = 110) -> list[pymupdf.Rect]:
    """Rectangles (page points) of advertisement blocks on a scanned page. Only the lower 60% is read: that is where they sit."""
    engine = _get_ocr()
    if engine is None:
        return []
    pr = page.rect
    clip = pymupdf.Rect(0, pr.height * 0.40, pr.width, pr.height)
    pm = page.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csRGB)
    img = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3)
    try:
        res, _ = engine(img)
    except Exception:  # noqa: BLE001
        return []
    lines = []  # (x0, y0, x1, y1, promo, readable)
    for box, text, score in res or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        t, sc = str(text), float(score)
        lines.append([min(xs), min(ys), max(xs), max(ys), bool(sc >= 0.5 and _PROMO_LINE.search(t)), sc >= 0.8 and t.isascii()])
    seeds = [ln for ln in lines if ln[4]]
    if not seeds:
        return []
    # Group promotional lines that are stacked close together, then take in the unreadable lines between and around them.
    seeds.sort(key=lambda ln: ln[1])
    groups: list[list[list]] = []
    for ln in seeds:
        h = ln[3] - ln[1]
        if groups and ln[1] - max(g[3] for g in groups[-1]) <= 3.2 * h:
            groups[-1].append(ln)
        else:
            groups.append([ln])
    px = pm.width / clip.width
    out = []
    for g in groups:
        x0, y0 = min(ln[0] for ln in g), min(ln[1] for ln in g)
        x1, y1 = max(ln[2] for ln in g), max(ln[3] for ln in g)
        h = max(ln[3] - ln[1] for ln in g)
        for ln in lines:  # lines the recogniser cannot read well, right next to the block
            if not ln[4] and not ln[5] and ln[3] >= y0 - 1.6 * h and ln[1] <= y1 + 1.6 * h and ln[2] >= x0 - 0.2 * (x1 - x0) and ln[0] <= x1 + 0.2 * (x1 - x0):
                x0, y0, x1, y1 = min(x0, ln[0]), min(y0, ln[1]), max(x1, ln[2]), max(y1, ln[3])
        out.append(pymupdf.Rect(clip.x0 + x0 / px - 14, clip.y0 + y0 / px - 6, clip.x0 + x1 / px + 14, clip.y0 + y1 / px + 8) & pr)
    return out


def _split_at_gaps(page: pymupdf.Page, rect: pymupdf.Rect, vertical: bool, k: float) -> list[pymupdf.Rect]:
    """Cut a detected line of text into the pieces that are separated by a wide gap.

    The detector often boxes a whole line, such as "the axial thrust.   http://www.rtuonline.com". A web address has no wide
    gap inside it, so each piece is judged on its own and only the address is ever removed, never the sentence beside it."""
    pm = page.get_pixmap(dpi=200, clip=rect, colorspace=pymupdf.csGRAY)
    ink = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width) < 160
    px = pm.width / rect.width
    along = ink.any(axis=1) if vertical else ink.any(axis=0)  # columns of ink along the text direction
    if not along.any():
        return []
    pieces = []
    for a, b in _runs(along, max(2, int(6.5 * k * px))):
        if vertical:
            pieces.append(pymupdf.Rect(rect.x0, rect.y0 + a / px, rect.x1, rect.y0 + (b + 1) / px))
        else:
            pieces.append(pymupdf.Rect(rect.x0 + a / px, rect.y0, rect.x0 + (b + 1) / px, rect.y1))
    return pieces


def _slanted_reads_as_url(page: pymupdf.Page, pts_pt: np.ndarray, angle: float) -> bool:
    """Read one slanted line of text: cut it out (everything outside the line is blanked), turn it upright, read it."""
    cv2 = mark_templates.cv2
    engine = _get_ocr()
    if cv2 is None or engine is None:
        return False
    x0, y0 = pts_pt.min(axis=0) - 4
    x1, y1 = pts_pt.max(axis=0) + 4
    clip = pymupdf.Rect(x0, y0, x1, y1) & page.rect
    if clip.is_empty:
        return False
    pm = page.get_pixmap(dpi=200, clip=clip, colorspace=pymupdf.csRGB)
    img = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3).copy()
    scale = pm.width / clip.width
    poly = ((pts_pt - [clip.x0, clip.y0]) * scale).astype(np.int32)
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.fillPoly(mask, [poly], 255)
    mask = cv2.dilate(mask, np.ones((7, 7), np.uint8))
    img[mask == 0] = 255
    h, w = img.shape[:2]
    for theta in (angle, -angle):  # the sign of the measured angle depends on the library: try both
        m = cv2.getRotationMatrix2D((w / 2, h / 2), theta, 1.0)
        cos, sin = abs(m[0, 0]), abs(m[0, 1])
        nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
        m[0, 2] += nw / 2 - w / 2
        m[1, 2] += nh / 2 - h / 2
        upright = cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
        if _read_url(engine, upright, (0, 2)):
            return True
    return False


def _find_body_url_marks(page: pymupdf.Page, dpi: int = 110) -> list:
    """Web-address text anywhere on a scanned page, whichever site it names, at any angle, even upside down.

    The text detector finds every line of text on the page. Lines that could be a watermark are read: straight lines are
    cut at wide gaps so that an address printed beside a sentence is judged on its own, slanted lines are cut out and turned
    upright. A line is returned only when what it says looks like a website address, so ordinary text is never touched.
    Returns page-space rectangles, or four-point quads for slanted lines."""
    cv2 = mark_templates.cv2
    engine = _get_ocr()
    if engine is None or cv2 is None:
        return []
    pr = page.rect
    k = max(pr.width, pr.height) / 842.0  # the sizes below were measured on an A4 sheet
    pm = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
    img = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3)
    try:
        boxes, _ = engine.text_detector(img)
    except Exception:  # noqa: BLE001
        return []
    px = pm.width / pr.width
    vertical, horizontal, slanted = [], [], []
    for b in boxes if boxes is not None else []:
        pts = np.array([[float(q[0]), float(q[1])] for q in b], np.float32)
        (_, _), (rw, rh), ang = cv2.minAreaRect(pts)
        length, thick = max(rw, rh) / px, min(rw, rh) / px
        if thick > 24 * k or length < 40 * k:
            continue
        long_angle = (ang if rw >= rh else ang + 90.0) % 180.0
        rect = pymupdf.Rect(pts[:, 0].min() / px, pts[:, 1].min() / px, pts[:, 0].max() / px, pts[:, 1].max() / px)
        if min(long_angle, 180.0 - long_angle) <= 8:
            horizontal.append(rect)
        elif abs(long_angle - 90.0) <= 8:
            vertical.append(rect)
        elif length <= 400 * k:
            slanted.append((pts / px, long_angle if long_angle <= 90 else long_angle - 180))
    if len(vertical) > 25:  # most of the page is sideways text (a rotated scan): not marks
        vertical = []
    hits: list = []
    pieces: list[pymupdf.Rect] = []
    items: list[tuple[np.ndarray, tuple[int, ...]]] = []
    for rects, is_vertical, cap in ((vertical, True, 30), (horizontal, False, 60)):
        for rect in rects[:cap]:
            for piece in _split_at_gaps(page, rect, is_vertical, k):
                length = piece.height if is_vertical else piece.width
                if 40 * k <= length <= 260 * k:
                    pad = pymupdf.Rect(piece.x0 - 2, piece.y0 - 2, piece.x1 + 2, piece.y1 + 2) & pr
                    cm = page.get_pixmap(dpi=200, clip=pad, colorspace=pymupdf.csRGB)
                    pieces.append(piece)
                    items.append((np.frombuffer(cm.samples, np.uint8).reshape(cm.height, cm.width, 3).copy(), (1, -1) if is_vertical else (0, 2)))
    for piece, hit in zip(pieces, _read_urls(engine, items) if items else [], strict=False):
        if hit:
            hits.append(piece)
    for pts_pt, angle in slanted[:8]:
        if _slanted_reads_as_url(page, pts_pt, angle):
            hits.append(pymupdf.Quad([pymupdf.Point(float(x), float(y)) for x, y in pts_pt[[0, 1, 3, 2]]]))
    return hits


def _find_raster_marks(
    page: pymupdf.Page, trust_geometry: bool = False, doc_marks: list | None = None, dpi: int = 200,
    confirmed: list | None = None,
) -> list[tuple[str, pymupdf.Rect]]:
    """Find baked-in website-address watermarks in the outer bands of a scanned page. Returns [(position, rect)].

    A candidate is a thin line of ink with the density of a line of text. It is removed when it is the known uoronline
    mark (about 165 x 13 pt, recognised by its size) or when its text reads as a website address, whichever site it
    names. A band that holds real text (a page with a text layer) is never touched."""
    pr = page.rect
    k = pr.width / 595.0  # the reference sizes were measured on A4
    found: list[tuple[str, pymupdf.Rect]] = []
    for name, fx0, fy0, fx1, fy1, vertical in _BANDS:
        clip = pymupdf.Rect(pr.width * fx0, pr.height * fy0, pr.width * fx1, pr.height * fy1)
        if page.get_text("text", clip=clip).strip():
            continue
        pm = page.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csGRAY)
        ink = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width) < 140
        px = pm.width / clip.width  # pixels per point
        if vertical:
            ink = ink.T  # work along the text direction in both cases: rows = thickness, columns = length
        for t0, t1 in _runs(ink.any(axis=1), 3):
            thick = (t1 - t0 + 1) / px
            if not 4 * k <= thick <= 22 * k:
                continue
            # Two marks can sit on the same line (left and right of a page): split the line wherever there is a wide gap.
            for seg0, seg1 in _runs(ink[t0 : t1 + 1].any(axis=0), max(3, int(18 * k * px))):
                length = (seg1 - seg0 + 1) / px
                if not 60 * k <= length <= 300 * k:
                    continue
                box = ink[t0 : t1 + 1, seg0 : seg1 + 1]
                if not 0.03 <= box.mean() <= 0.6:  # text-like density, not a solid bar or a smudge
                    continue
                if vertical:  # rows were x, columns were y
                    rect = pymupdf.Rect(clip.x0 + t0 / px, clip.y0 + seg0 / px, clip.x0 + (t1 + 1) / px, clip.y0 + (seg1 + 1) / px)
                else:
                    rect = pymupdf.Rect(clip.x0 + seg0 / px, clip.y0 + t0 / px, clip.x0 + (seg1 + 1) / px, clip.y0 + (t1 + 1) / px)
                known = 7 * k <= thick <= 18 * k and 130 * k <= length <= 200 * k and abs(length - 169 * k) < 25 * k
                # The same mark is printed on every page of a file: once one copy has been read as a web address, an
                # identical picture is accepted without reading it again (OCR is by far the slowest step).
                group = name if vertical else "h"
                pic = mark_templates.tight(mark_templates.crop_gray(page, rect)) if mark_templates.available() else None
                seen_before = pic is not None and confirmed is not None and any(
                    g == group and mark_templates._same_picture(pic, t) for g, t in confirmed
                )
                if (known and trust_geometry) or seen_before or _reads_as_url(page, rect, vertical):
                    found.append((name, rect))
                    if pic is not None and confirmed is not None and not seen_before and len(confirmed) < 24:
                        confirmed.append((group, pic))
                    if doc_marks is not None and not vertical and len(doc_marks) < 2 and mark_templates.available():
                        crop = mark_templates.tight(mark_templates.crop_gray(page, rect))
                        if not any(mark_templates._same_picture(crop, t) for _n, t in doc_marks):
                            doc_marks.append((f"doc-{len(doc_marks)}", crop))  # this file's own mark, matched on its other pages
    return found


def _white_out(page: pymupdf.Page, rect: pymupdf.Rect) -> None:
    try:
        page.draw_rect(pymupdf.Rect(rect.x0 - 3, rect.y0 - 2, rect.x1 + 3, rect.y1 + 2), color=None, fill=(1, 1, 1), overlay=True)
    except Exception:  # noqa: BLE001 - corrupted page /Contents dictionary
        pass


# Brand colours for the footer badge (the same yellow and black as the website).
_YELLOW = (0.980, 0.800, 0.082)  # #FACC15
_BLACK = (0.07, 0.07, 0.07)


def _draw_footer(page: pymupdf.Page, cx: float, cy: float, cfg: WatermarkConfig) -> None:
    """Draw the footer badge centred on (cx, cy): bold black text on a yellow label with a black outline and a hard
    offset shadow (the site's look), clickable as a whole."""
    font = pymupdf.Font("hebo")  # Helvetica Bold
    size = 10.5
    text_w = font.text_length(cfg.new_text, size)
    w, h = text_w + 26, 19.0
    cx = min(max(cx, w / 2 + 6), page.rect.width - w / 2 - 6)
    badge = pymupdf.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    try:
        page.draw_rect(pymupdf.Rect(badge.x0 + 1.8, badge.y0 + 1.8, badge.x1 + 1.8, badge.y1 + 1.8), color=None, fill=_BLACK, overlay=True)
        page.draw_rect(badge, color=_BLACK, fill=_YELLOW, width=1.1, overlay=True)
        tw = pymupdf.TextWriter(page.rect)
        tw.append(pymupdf.Point(badge.x0 + 13, cy + size * 0.34), cfg.new_text, font=font, fontsize=size)
        tw.write_text(page, color=_BLACK, overlay=True)
    except Exception:  # noqa: BLE001 - corrupted page /Contents dictionary
        pass
    try:
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(badge.x0, badge.y0, badge.x1 + 2, badge.y1 + 2), "uri": cfg.link_url})
    except Exception:  # noqa: BLE001 - corrupted /Annots dict on page must not fail the branding
        pass


def _remove_text_marks(page: pymupdf.Page, matches: list[dict]) -> None:
    """Remove every text watermark (the footer is added separately, always at the bottom of the page)."""
    try:
        for m in matches:
            for ch in m["chars"]:
                if ch["c"].strip():
                    page.add_redact_annot(_shrink(pymupdf.Rect(ch["bbox"])), fill=False)
        # Remove only text: keep images and vector graphics.
        try:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        except TypeError:  # older PyMuPDF
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
    except Exception:  # noqa: BLE001 - malformed annotation dictionary in source file
        pass


FOOTER_STRIP = 30.0  # points added at the bottom of a page whose content reaches the edge


def _ensure_footer(page: pymupdf.Page, cfg: WatermarkConfig) -> bool:
    """Every page must carry the footer. Write it at the bottom centre; if there is content there, add a clean strip
    below the page instead of drawing over it. Returns True when the page had to be extended."""
    try:
        r = page.rect
        probe = pymupdf.Rect(r.width * 0.20, r.height - FOOTER_STRIP, r.width * 0.80, r.height)
        busy = False
        try:
            if page.get_text("text", clip=probe).strip():
                busy = True
            else:
                pm = page.get_pixmap(dpi=100, clip=probe, colorspace=pymupdf.csGRAY)
                ink = np.frombuffer(pm.samples, np.uint8) < 150
                busy = bool(ink.mean() > 0.0015)
        except Exception:  # noqa: BLE001
            busy = False
        extended = False
        if busy and page.rotation == 0:
            mb = page.mediabox
            page.set_mediabox(pymupdf.Rect(mb.x0, mb.y0, mb.x1, mb.y1 + FOOTER_STRIP))
            page.set_cropbox(page.mediabox)
            extended = True
            r = page.rect
            # A scan can hold image content below the old page edge that the extension now reveals: the strip is cleaned first.
            try:
                page.draw_rect(pymupdf.Rect(0, r.height - FOOTER_STRIP, r.width, r.height), color=None, fill=(1, 1, 1), overlay=True)
            except Exception:  # noqa: BLE001
                pass
        _draw_footer(page, r.width / 2, r.height - 17.0, cfg)
        return extended
    except Exception:  # noqa: BLE001
        return False


def replace_watermarks(doc: pymupdf.Document, cfg: WatermarkConfig, log: Callable[[str], None] = lambda _: None) -> WatermarkResult:
    """Replace the watermark on every page of an open document (in place)."""
    res = WatermarkResult()
    missing: set[int] = set()
    doc_marks: list[tuple[str, np.ndarray]] = []  # pictures of this file's own edge watermark
    confirmed = _CONFIRMED  # marks already read as a web address (kept for the whole run, so OCR is paid once per mark)
    seen_tone_xrefs: set[int] = set()
    for page in doc:
        if cfg.raster_fallback and tone.available():
            cleared = tone.remove_tone_marks(doc, page, seen_xrefs=seen_tone_xrefs)
            if cleared:
                res.tone_removed += cleared
                res.replaced += cleared
                log(f"page {page.number + 1}: slanted watermark cleared from the scan")
        # The source file's own hyperlinks to the source site (usually laid over its watermark) must not survive.
        try:
            for link in page.get_links():
                uri = (link.get("uri") or "").lower()
                if link.get("kind") == pymupdf.LINK_URI and any(t.lower() in uri for t in cfg.find_texts):
                    try:
                        page.delete_link(link)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001 - malformed /Annots dict in source file
            pass
        matches = _find_matches(page, cfg.find_texts)
        if matches:
            _remove_text_marks(page, matches)
            res.replaced += len(matches)
            res.pages_text += 1
            log(f"page {page.number + 1}: removed {len(matches)} text watermark(s)")
        else:
            marks = _find_raster_marks(page, cfg.trust_known_geometry, doc_marks, confirmed=confirmed) if cfg.raster_fallback else []
            if marks:
                for _name, rect in marks:
                    _white_out(page, rect)
                res.replaced += len(marks)
                res.pages_raster += 1
                log(f"page {page.number + 1}: baked-in watermark removed at {', '.join(n for n, _ in marks)}")
            else:
                res.pages_missing += 1
                missing.add(page.number)
    # Second pass: copies of a known mark inside the page body (found by picture, not by position).
    if cfg.raster_fallback and mark_templates.available():
        templates = mark_templates.load_templates() + doc_marks
        for page in doc:
            if page.get_text("text").strip():  # a page with real text is never touched by picture matching
                continue
            for rect, score in mark_templates.find_marks(page, templates):
                # A weaker match (the mark partly covered by text) is only accepted when the text in it reads as a web address.
                if score < mark_templates.SURE and not _reads_as_url(page, rect, False):
                    continue
                _white_out(page, rect)
                res.replaced += 1
                res.inline_removed += 1
                if page.number in missing:  # this page did have a watermark after all
                    missing.discard(page.number)
                    res.pages_missing -= 1
    # Web-address text in the middle of a scanned page (a sideways mark in the gutter, an address inside the text).
    if cfg.raster_fallback and ocr_available():
        for page in doc:
            if page.get_text("text").strip():
                continue
            for rect in _find_body_url_marks(page):
                if isinstance(rect, pymupdf.Quad):
                    page.draw_quad(rect, color=(1, 1, 1), fill=(1, 1, 1), width=2.5, overlay=True)
                else:
                    _white_out(page, rect)
                res.replaced += 1
                res.body_removed += 1
                log(f"page {page.number + 1}: web address removed from the page body")
    # Advertisement blocks sit at the end of the file, so only the last page is read for them.
    if cfg.raster_fallback and ocr_available():
        for page in list(doc)[-1:]:
            if page.get_text("text").strip():
                continue
            for block in _find_promo_blocks(page):
                _white_out(page, block)
                res.replaced += 1
                res.promo_removed += 1
                log(f"page {page.number + 1}: advertisement block removed")
    # The footer always goes at the very bottom of the page, never where a source mark happened to be.
    for page in doc:
        try:
            res.pages_extended += int(_ensure_footer(page, cfg))
            res.footers_added += 1
        except Exception:  # noqa: BLE001
            pass
    try:
        res.footer_pages = sum(1 for page in doc if cfg.new_text in page.get_text("text"))
    except Exception:  # noqa: BLE001
        res.footer_pages = res.footers_added
    return res
