"""Shared scraper for the course-style sites (uoronline.com, rtuonline.com): they use one template.

A course page lists sections such as "BCA 1 SEMESTER PAPERS" / "RTU BCA 3rd Semester Papers" / "BA PART 2 PAPERS", each followed by
links to /papers/<slug>.html. Every paper page wraps /papers/<slug>.pdf, so the PDF URL is derived from the page URL.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from urllib.parse import urlsplit

from app.scrape.http import Fetcher
from app.scrape.listing import parse_listing
from app.scrape.model import Entity, Placement, Resource
from app.scrape.text import parse_uor_slug, slugify, smart_title

log = logging.getLogger(__name__)

_SECTION_RE = re.compile(
    r"^(?P<course>.+?)\s+(?:PART\s+(?P<part>\d+)|(?P<sem>\d+)(?:ST|ND|RD|TH)?\s+SEMESTER|(?P<year>\d+)(?:ST|ND|RD|TH)?\s+YEAR)\s+PAPERS?$",
    re.I,
)


def parse_section(heading: str) -> tuple[str | None, int | None]:
    m = _SECTION_RE.match(heading.strip())
    if not m:
        return None, None
    if m.group("part"):
        return "part", int(m.group("part"))
    if m.group("sem"):
        return "semester", int(m.group("sem"))
    return "year", int(m.group("year"))


def build_title(subject: str | None, code: str | None, course: str, term_kind: str | None, term_n: int | None,
                session: str | None, year: int | None, raw: str) -> str:
    if not subject:
        return smart_title(raw.lower().replace("-", " ")) if raw else "Untitled paper"
    term = ""
    if term_kind and term_n:
        term = {"part": f"Part {term_n}", "semester": f"Semester {term_n}", "year": f"Year {term_n}"}[term_kind]
    when = " ".join(x for x in (session, str(year) if year else "") if x)
    head = f"{subject} ({code})" if code else subject
    tail = " ".join(x for x in (course, term) if x)
    return f"{head} - {tail}" + (f", {when}" if when else "")


def scrape_family(
    fetcher: Fetcher,
    only: set[str] | None,
    *,
    site: str,
    base: str,
    discover: Callable[[Fetcher], list[tuple[str, str]]],
    course_name: Callable[[str, str], str],
) -> tuple[list[Entity], list[Resource], list[dict]]:
    """Returns (entities, resources, problems). `discover` gives [(course slug, page url)], `course_name(slug, page title)`."""
    entities: list[Entity] = []
    problems: list[dict] = []
    by_key: dict[str, Resource] = {}
    host = urlsplit(base).netloc
    courses = discover(fetcher)
    log.info("%s: %d course pages discovered", site, len(courses))

    for slug, url in courses:
        if only and slug not in only:
            continue
        html = fetcher.get(url)
        if html is None:
            problems.append({"type": "course_page_missing", "url": url})
            continue
        listing = parse_listing(html, url)
        name = course_name(slug, listing.title)
        positions: dict[str, int] = {}
        sections: list[str] = []
        count = 0
        for link in listing.links:
            p = urlsplit(link.href)
            if link.in_button or not p.path.startswith("/papers/") or not p.path.endswith(".html"):
                continue
            section = link.heading or ""
            term_kind, term_n = parse_section(section)
            stem0 = p.path.removeprefix("/papers/").removesuffix(".html")
            if term_kind is None:
                m_sem = re.search(r"(?:^|-)(\d)-sem(?:-|$)", stem0)
                if m_sem:
                    term_kind, term_n = "semester", int(m_sem.group(1))
            if section not in sections:
                sections.append(section)
            positions[section] = positions.get(section, 0) + 1
            stem = p.path.removeprefix("/papers/").removesuffix(".html")
            key = f"{site}:{stem}"
            page_url = f"https://{host}{p.path}"
            parsed = parse_uor_slug(stem)
            flags = list(parsed.flags)
            if term_kind is None:
                flags.append("unparsed_section")
            placement = Placement(
                entity_type="course", entity_slug=slug, entity_name=name, section=section,
                section_key=slugify(section), position=positions[section], term_kind=term_kind, term_number=term_n,
            )
            res = by_key.get(key)
            if res is None:
                res = Resource(
                    site=site, source_key=key, slug=slugify(stem), kind="question_paper",
                    title=build_title(parsed.subject, parsed.paper_code, name, term_kind, term_n, parsed.session, parsed.year, stem),
                    raw_title=link.text or stem, pdf_url=page_url.removesuffix(".html") + ".pdf", page_url=page_url,
                    year=parsed.year, session=parsed.session, subject=parsed.subject, paper_code=parsed.paper_code,
                    flags=flags, tags=["new_syllabus"] if "new_syllabus" in flags else [],
                )
                by_key[key] = res
            res.placements.append(placement)
            if "unparsed_section" in flags:
                problems.append({"type": "unparsed_section", "key": key, "section": section, "course": slug})
            count += 1
        entities.append(Entity(site=site, type="course", slug=slug, name=name, url=url, resource_count=count, sections=sections))
        log.info("%s: %-22s %4d links in %d sections", site, slug, count, len(sections))

    resources = list(by_key.values())
    used: set[str] = set()
    for r in resources:
        names = sorted({p.entity_name for p in r.placements})
        terms = sorted({(p.term_kind, p.term_number) for p in r.placements if p.term_kind})
        if r.subject:
            term_txt = " & ".join({"part": f"Part {n}", "semester": f"Semester {n}", "year": f"Year {n}"}[k] for k, n in terms)
            when = " ".join(x for x in (r.session, str(r.year) if r.year else "") if x)
            head = f"{r.subject} ({r.paper_code})" if r.paper_code else r.subject
            tail = " ".join(x for x in (" / ".join(names), term_txt) if x)
            r.title = f"{head} - {tail}" + (f", {when}" if when else "")
        base_slug, n = r.slug, 2
        while r.slug in used:
            r.slug, n = f"{base_slug}-{n}", n + 1
        used.add(r.slug)
    for r in resources:
        for f in r.flags:
            if f in ("no_subject", "no_year", "short_subject", "no_term_in_slug"):
                problems.append({"type": f, "key": r.source_key, "title": r.raw_title})
    return entities, resources, problems
