"""rtuonline.com: Rajasthan Technical University (RTU) question papers.

Same template as uoronline.com. The home page links the course pages (/bca.html, /mba.html ...) and the B.Tech branch pages
(/btech-cs-question-papers.html ...); every one of them holds "RTU <course> 3rd Semester Papers" sections.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from app.scrape.family import scrape_family
from app.scrape.http import Fetcher
from app.scrape.listing import parse_listing
from app.scrape.model import Entity, Resource
from app.scrape.text import smart_title

SITE = "rtuonline"
BASE = "https://www.rtuonline.com/"
NOT_COURSES = {"rtu-syllabus", "index", "contact", "about", "privacy", "terms", "disclaimer", "sitemap"}
FIRST_YEAR_SLUG = "btech-1st-year"
_COURSE_PAGE = re.compile(r"^/([a-z0-9-]+)\.html$")


def discover_courses(fetcher: Fetcher) -> list[tuple[str, str]]:
    """[(slug, page_url)] from the home page: top-level .html pages that are not papers, syllabus or site pages."""
    html = fetcher.get(BASE)
    if html is None:
        raise RuntimeError("rtuonline home page not found")
    out: dict[str, str] = {}
    for link in parse_listing(html, BASE).links:
        p = urlsplit(link.href)
        if p.netloc and not p.netloc.endswith("rtuonline.com"):
            continue
        m = _COURSE_PAGE.match(p.path)
        if not m or m.group(1) in NOT_COURSES:
            continue
        slug = m.group(1).removesuffix("-question-papers")
        out[slug] = urljoin(BASE, p.path)
    # The home page itself now holds the B.Tech 1st year papers (1st and 2nd semester, all branches) in one section.
    out.setdefault(FIRST_YEAR_SLUG, BASE)
    return sorted(out.items())


def course_name(slug: str, page_title: str) -> str:
    """Page titles look like 'RTU B.Tech CS Related (AI AIDS AIML IT) Question Papers PDF - 3rd to 8th Sem | ...'."""
    if slug == FIRST_YEAR_SLUG:
        return "B.Tech 1st Year"
    t = page_title.split("|")[0].split(" PDF")[0].strip()
    t = re.sub(r"^RTU\s+", "", t, flags=re.I)
    t = re.sub(r"\s+Question Papers.*$", "", t, flags=re.I).strip()
    return t or smart_title(slug.replace("-", " "))


def scrape(fetcher: Fetcher, only: set[str] | None = None) -> tuple[list[Entity], list[Resource], list[dict]]:
    return scrape_family(fetcher, only, site=SITE, base=BASE, discover=discover_courses, course_name=course_name)
