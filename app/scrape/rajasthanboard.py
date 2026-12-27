"""rajasthanboard.com: Rajasthan Board (RBSE / BSER) question papers for KG and Classes 1 to 12, D.El.Ed, RSOS and PDU-STSE.

Site structure (see the site's sitemap.xml):
- Class 10: / (home page)
- Classes 1-9, 11, 12 and KG1/KG2: /rajasthan-board-class-<n>.html
- D.El.Ed: /rajasthan-deled-question-papers.html, RSOS: /rsos-question-papers.html, PDU-STSE: /pdu-stse.html

Each page contains section headings (Final Papers, Pre-Board / Half-Yearly, Model Papers, Unit-Test)
with links to /papers/<slug>.html wrapping /papers/<slug>.pdf.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

from app.scrape.http import Fetcher
from app.scrape.listing import host_key, parse_listing
from app.scrape.model import Entity, Placement, Resource
from app.scrape.text import slugify, smart_title

log = logging.getLogger(__name__)

SITE = "rajasthanboard"
BASE = "https://www.rajasthanboard.com"
BOARD_SLUG = "uni-rajasthanboard"
BOARD_NAME = "RBSE (Rajasthan Board of Secondary Education)"

CLASS_PAGES: list[tuple[int | str, str]] = [
    ("kg1", f"{BASE}/rajasthan-board-class-kg1.html"),
    ("kg2", f"{BASE}/rajasthan-board-class-kg2.html"),
    *[(n, f"{BASE}/rajasthan-board-class-{n}.html") for n in range(1, 10)],
    (10, f"{BASE}/"),
    (11, f"{BASE}/rajasthan-board-class-11.html"),
    (12, f"{BASE}/rajasthan-board-class-12.html"),
]

# Pages that are not a school class: (key, label, url). Each paper's section is the page's own heading.
EXTRA_PAGES: list[tuple[str, str, str]] = [
    ("deled", "D.El.Ed", f"{BASE}/rajasthan-deled-question-papers.html"),
    ("rsos", "RSOS", f"{BASE}/rsos-question-papers.html"),
    ("pdu-stse", "PDU-STSE", f"{BASE}/pdu-stse.html"),
]
_ORD = {1: "1st", 2: "2nd"}


def _extra_section(label: str, heading: str) -> str:
    """'Rajasthan Board D.El.Ed 1st Year Papers' -> 'D.El.Ed 1st Year'."""
    h = re.sub(r"^Rajasthan Board\s+", "", heading.strip(), flags=re.I)
    h = re.sub(r"\s+(Question\s+)?Papers$", "", h, flags=re.I).strip()
    return h or label


def _extra_title(stem: str, label: str) -> dict | None:
    """Readable title for D.El.Ed / RSOS papers (their file names do not start with 'rajasthan-board-class-')."""
    ym = re.search(r"-((?:19|20)\d\d)$", stem)
    year = int(ym.group(1)) if ym else None
    rest = stem[: ym.start()] if ym else stem
    if stem.startswith("deled-"):
        m = re.match(r"^deled-(\d)-year-(.+)$", rest)
        if m:
            subject = smart_title(m.group(2).replace("-", " "))
            tail = f"D.El.Ed {_ORD.get(int(m.group(1)), m.group(1) + 'th')} Year" + (f", {year}" if year else "")
            return {"title": f"{subject} - {tail}", "subject": subject, "year": year}
    if stem.startswith("rsos-class-"):
        m = re.match(r"^rsos-class-(\d+)-(.+?)(?:-(\d{3}))?$", rest)
        if m:
            subject = smart_title(m.group(2).replace("-", " "))
            code = f" ({m.group(3)})" if m.group(3) else ""
            tail = f"RSOS Class {m.group(1)}" + (f", {year}" if year else "")
            return {"title": f"{subject}{code} - {tail}", "subject": subject, "paper_code": m.group(3), "year": year}
    return None


def parse_rbse_slug(slug: str, heading: str = "") -> dict:
    """Extract clean title, subject, code, year, session, and kind from slug and section heading."""
    s = slug.lower().strip()
    m = re.match(r"^rajasthan-board-class-(\d+)-(.*)$", s)
    if not m:
        # Other slugs (for example the KG / UKG classes) keep their plain title, but a year at the end is still the year.
        ym2 = re.search(r"-((?:19|20)\d\d)$", s)
        return {
            "title": smart_title(s.replace("-", " ")),
            "subject": smart_title(s.replace("-", " ")),
            "paper_code": None,
            "year": int(ym2.group(1)) if ym2 else None,
            "session": None,
            "kind": "question_paper",
            "class_num": None,
        }

    cls_num = m.group(1)
    rest = m.group(2)

    year = None
    session = None
    ym = re.search(r"-(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)-)?(20\d\d)$", rest)
    if ym:
        session = ym.group(1).title() if ym.group(1) else None
        year = int(ym.group(2))
        rest = rest[: ym.start()]

    kind = "question_paper"
    p_type = ""
    if rest.startswith("model-") or "model" in heading.lower():
        p_type = "Model Paper"
        kind = "mock_test"
        rest = re.sub(r"^model-paper-|^model-", "", rest)
    elif rest.startswith("hy-") or "half-yearly" in heading.lower():
        p_type = "Half Yearly"
        rest = re.sub(r"^hy-", "", rest)
    elif rest.startswith("unit-test-") or "unit-test" in heading.lower():
        p_type = "Unit Test"
        rest = re.sub(r"^unit-test-", "", rest)
    elif "pre-board" in heading.lower():
        p_type = "Pre Board"

    code = None
    cm = re.search(r"-(s-\d+|ss-\d+|v-\d+|\d{3,5})$", rest)
    if cm:
        code = cm.group(1).upper()
        rest = rest[: cm.start()]

    subject = smart_title(rest.replace("-", " ")).strip()
    subject = re.sub(r"\s+", " ", subject)

    exam_tag = f"RBSE Class {cls_num}"
    if p_type:
        exam_tag += f" {p_type}"

    when = " ".join(x for x in (session, str(year) if year else "") if x)
    code_part = f" ({code})" if code else ""
    tail = exam_tag + (f", {when}" if when else "")
    full_title = f"{subject}{code_part} - {tail}"

    return {
        "title": full_title,
        "subject": subject,
        "paper_code": code,
        "year": year,
        "session": session,
        "kind": kind,
        "class_num": cls_num,
    }


def _clean_section(heading: str, cls_num: int | str) -> str:
    cls_num = str(cls_num).upper() if isinstance(cls_num, str) else cls_num
    h = heading.strip().lower()
    if "model" in h:
        sec = "Model Papers (Sample Papers)"
    elif "pre-board" in h or "half-yearly" in h:
        sec = "Pre-Board / Half-Yearly"
    elif "unit-test" in h:
        sec = "Unit-Test & Quarterly"
    else:
        sec = "Final Papers"
    return f"Class {cls_num} - {sec}"


def scrape(
    fetcher: Fetcher, only: set[str] | None = None
) -> tuple[list[Entity], list[Resource], list[dict]]:
    """Scrapes every class page, D.El.Ed, RSOS and PDU-STSE from rajasthanboard.com."""
    entities: list[Entity] = []
    problems: list[dict] = []
    by_key: dict[str, Resource] = {}
    positions: dict[str, int] = {}
    all_sections: list[str] = []
    total_papers = 0

    # (class number or key, url, extra label or None): classes first, then the other pages
    classes_to_run: list[tuple[int | str, str, str | None]] = [(c, u, None) for c, u in CLASS_PAGES]
    classes_to_run += [(key, u, label) for key, label, u in EXTRA_PAGES]
    if only:
        classes_to_run = [
            (c, u, x) for c, u, x in classes_to_run if f"class-{c}" in only or f"{c}" in only
        ]

    for cls_num, url, extra in classes_to_run:
        html = fetcher.get(url)
        if html is None:
            problems.append({"type": "class_page_missing", "url": url, "class": cls_num})
            continue

        listing = parse_listing(html, url)
        class_count = 0

        for link in listing.links:
            p = urlsplit(link.href)
            if link.in_button or not p.path.startswith("/papers/") or not p.path.endswith(".html"):
                continue

            stem = p.path.removeprefix("/papers/").removesuffix(".html")
            key = f"{SITE}:{stem}"
            page_url = f"{BASE}/papers/{stem}.html"
            pdf_url = f"{BASE}/papers/{stem}.pdf"

            raw_heading = link.heading or "Final Papers"
            section = _extra_section(extra, raw_heading) if extra else _clean_section(raw_heading, cls_num)
            if section not in all_sections:
                all_sections.append(section)
            positions[section] = positions.get(section, 0) + 1

            parsed = parse_rbse_slug(stem, "" if extra else raw_heading)
            if extra:
                parsed.update(_extra_title(stem, extra) or {})
            tags = ["rbse", cls_num if extra else f"class-{cls_num}", "rajasthan-board"]

            placement = Placement(
                entity_type="board",
                entity_slug=BOARD_SLUG,
                entity_name=BOARD_NAME,
                section=section,
                section_key=slugify(section),
                position=positions[section],
            )

            res = by_key.get(key)
            if res is None:
                res = Resource(
                    site=SITE,
                    source_key=key,
                    slug=slugify(stem),
                    kind=parsed["kind"],
                    title=parsed["title"],
                    raw_title=link.text or stem,
                    pdf_url=pdf_url,
                    page_url=page_url,
                    year=parsed["year"],
                    session=parsed["session"],
                    subject=parsed["subject"],
                    paper_code=parsed["paper_code"],
                    flags=[],
                    tags=tags,
                )
                by_key[key] = res
            res.placements.append(placement)
            class_count += 1
            total_papers += 1

        log.info("%s: %-9s -> %4d papers", SITE, f"Class {cls_num}" if not extra else extra, class_count)

    board_entity = Entity(
        site=SITE,
        type="board",
        slug=BOARD_SLUG,
        name=BOARD_NAME,
        url=BASE,
        resource_count=total_papers,
        sections=all_sections,
    )
    entities.append(board_entity)

    resources = list(by_key.values())
    used: set[str] = set()
    for r in resources:
        base_slug, n = r.slug, 2
        while r.slug in used:
            r.slug, n = f"{base_slug}-{n}", n + 1
        used.add(r.slug)

    log.info("%s: total %d papers discovered across all pages", SITE, len(resources))
    return entities, resources, problems


def check_hosts(url: str) -> bool:
    return host_key(url).startswith("rajasthanboard.com/")
