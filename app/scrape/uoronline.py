"""uoronline.com: University of Rajasthan question papers.

Structure (verified against the live site): the home page lists the courses; every course page
(/<course>.html, and "/" for BSc) holds sections like "BCA 1 SEMESTER PAPERS" / "BA PART 2 PAPERS", each followed by
links to /papers/<slug>.html. Every paper page wraps /papers/<slug>.pdf, so the PDF URL is derived from the page URL.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin, urlsplit

from app.scrape.family import parse_section, scrape_family  # noqa: F401 - parse_section is re-exported
from app.scrape.http import Fetcher
from app.scrape.listing import host_key, parse_listing
from app.scrape.model import Entity, Resource
from app.scrape.text import clean_link_text

log = logging.getLogger(__name__)
SITE = "uoronline"
BASE = "https://www.uoronline.com/"

# Display names; anything not listed falls back to the upper-cased slug.
COURSE_NAMES = {
    "b-ed": "B.Ed", "ba": "BA", "babed": "BA B.Ed", "ballb": "BA LLB", "barch": "B.Arch", "bba": "BBA", "bca": "BCA",
    "bcom": "BCom", "bped": "B.P.Ed", "bsc": "BSc", "bscbed": "BSc B.Ed", "be": "BE", "llb": "LLB", "llm": "LLM",
    "ma": "MA", "mba": "MBA", "mca": "MCA", "mcom": "MCom", "me": "ME", "mfac": "MFAC", "mhrm": "MHRM", "mped": "M.P.Ed",
    "mphil": "M.Phil", "msc": "MSc", "mta": "MTA", "phd": "PhD",
}
_COURSE_PAGE = re.compile(r"^/([a-z0-9-]+)\.html$")
NOT_COURSES = {"index", "contact", "about", "privacy", "terms", "disclaimer", "sitemap", "papers-send"}


def discover_courses(fetcher: Fetcher) -> list[tuple[str, str]]:
    """[(slug, page_url)] from the home page. BSc lives at the root URL."""
    html = fetcher.get(BASE)
    if html is None:
        raise RuntimeError("uoronline home page not found")
    listing = parse_listing(html, BASE)
    out: dict[str, str] = {}
    for link in listing.links:
        p = urlsplit(link.href)
        if p.netloc and not p.netloc.endswith("uoronline.com"):
            continue
        path = p.path
        if path in ("", "/"):
            if "b.sc" in link.text.lower() or "bsc" in link.text.lower():
                out["bsc"] = BASE
            continue
        m = _COURSE_PAGE.match(path)
        if not m:
            continue
        stem = m.group(1).removesuffix("-question-papers")
        if stem in NOT_COURSES or stem.startswith("papers/"):
            continue
        if stem in COURSE_NAMES or len(stem) <= 12:
            out[stem] = urljoin(BASE, path)
    return sorted(out.items())


def course_name(slug: str, _page_title: str) -> str:
    return COURSE_NAMES.get(slug, slug.upper())


def scrape(fetcher: Fetcher, only: set[str] | None = None) -> tuple[list[Entity], list[Resource], list[dict]]:
    """Returns (entities, resources, problems). `only` limits to some course slugs (for quick runs)."""
    return scrape_family(fetcher, only, site=SITE, base=BASE, discover=discover_courses, course_name=course_name)


def check_hosts(url: str) -> bool:
    return host_key(url).startswith("uoronline.com/")


__all__ = ["scrape", "SITE", "clean_link_text"]
