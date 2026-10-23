"""pyqonline.com: competitive exams (/exam/<slug>/), school boards (/school/<slug>/) and a directory of sister
university sites (/university/).

Entity pages use two templates (static link lists, and a JS `pyqData = [...]` array), and some exams have nested
sub-pages (e.g. /exam/upsc/cse.html). Paper links are either direct PDFs (.../papers/x.pdf) or small HTML pages that
wrap the same-named PDF (.../papers/x.html -> x.pdf), so no paper page needs to be fetched.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin, urlsplit

from app.scrape.http import Fetcher
from app.scrape.listing import Link, host_key, parse_listing
from app.scrape.model import Entity, Placement, Resource
from app.scrape.text import classify_resource, clean_link_text, parse_exam_slug, slugify, smart_title

log = logging.getLogger(__name__)
SITE = "pyqonline"
BASE = "https://www.pyqonline.com"
HOSTS = {"www.pyqonline.com", "pyqonline.com"}
JS_LABELS = {"PYQ": "Old Question Papers", "MOCK": "Mock Tests", "MOCK TEST": "Mock Tests", "SYLLABUS": "Syllabus",
             "NOTES": "Notes", "ANSWER KEY": "Answer Keys"}
_SLUG_OK = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def entity_full_name(title: str | None, slug: str) -> str | None:
    if not title:
        return None
    t = re.sub(r"[^\w\s&,'().-]", " ", title.split("|")[0])  # drop emoji
    t = " ".join(t.split())
    m = re.split(r"\s(?:Old\s+)?Question\s+Papers?|\sPYQ\b|\sNotes\b|,\s*India", t, maxsplit=1, flags=re.I)
    name = m[0].strip(" ,-")
    return name if len(name) >= 3 else None


def _entity_links(fetcher: Fetcher, kind: str) -> list[tuple[str, str, str]]:
    """[(slug, url, label)] from /exam/ or /school/ index pages."""
    url = f"{BASE}/{kind}/"
    html = fetcher.get(url)
    if html is None:
        return []
    out: dict[str, tuple[str, str, str]] = {}
    for link in parse_listing(html, url).links:
        p = urlsplit(link.href)
        m = re.fullmatch(rf"/{kind}/([^/]+)/?", p.path)
        if p.netloc.lower() in HOSTS and m and _SLUG_OK.match(m.group(1)):
            out.setdefault(m.group(1), (m.group(1), f"{BASE}/{kind}/{m.group(1)}/", link.text))
    return sorted(out.values())


def _classify_href(href: str, entity_prefix: str) -> str:
    """'pdf' | 'paper_page' | 'subpage' | 'ignore' for a link found on an entity page."""
    p = urlsplit(href)
    if p.netloc.lower() not in HOSTS or not p.path.startswith(entity_prefix):
        return "ignore"
    rest = p.path[len(entity_prefix):].strip("/")
    if not rest:
        return "ignore"
    if rest.lower().endswith(".pdf"):
        return "pdf"
    if rest.lower().endswith(".html"):
        return "paper_page" if rest.count("/") >= 1 else "subpage"
    return "ignore"


def _section_for(link: Link, name: str) -> str:
    if link.origin.startswith("js:"):
        raw = re.sub(r"(Data|List|Array)$", "", link.origin[3:])
        label = re.sub(r"(?<!^)([A-Z])", r" \1", raw).strip().upper()
        return f"{name} {JS_LABELS.get(label, smart_title(label.lower()))}"
    return link.heading or f"{name} Papers"


def scrape(
    fetcher: Fetcher, only: set[str] | None = None, include_universities: bool = True
) -> tuple[list[Entity], list[Resource], list[dict]]:
    entities: list[Entity] = []
    problems: list[dict] = []
    by_pdf: dict[str, Resource] = {}
    used_slugs: set[str] = set()

    for kind, etype in (("exam", "exam"), ("school", "board")):
        found = _entity_links(fetcher, kind)
        log.info("pyqonline: %d %s pages discovered", len(found), kind)
        for slug, url, label in found:
            if only and slug not in only:
                continue
            prefix = f"/{kind}/{slug}/"
            queue: list[tuple[str, str | None]] = [(url, None)]  # (page url, sub-page title)
            seen_pages: set[str] = set()
            full_name = None
            sections: list[str] = []
            count = 0
            positions: dict[tuple[str | None, str], int] = {}
            first_name = smart_title(slug.replace("-", " ")) if len(slug) > 4 else slug.upper()
            name = first_name
            while queue and len(seen_pages) < 40:
                page_url, group = queue.pop(0)
                if page_url in seen_pages:
                    continue
                seen_pages.add(page_url)
                html = fetcher.get(page_url)
                if html is None:
                    problems.append({"type": "page_missing", "url": page_url})
                    continue
                listing = parse_listing(html, page_url)
                if page_url == url:
                    full_name = entity_full_name(listing.title, slug)
                    name = (label or "").strip() or first_name
                for link in listing.links:
                    if link.in_button and not link.origin.startswith("js:") and "#" in link.href:
                        # navigation buttons such as ".../cse.html#list" lead to sub-pages
                        pass
                    href = link.href.split("#")[0]
                    cls = _classify_href(href, prefix)
                    if cls == "ignore":
                        continue
                    if cls == "subpage":
                        if href not in seen_pages and href != page_url:
                            queue.append((href, link.text.strip() or smart_title(urlsplit(href).path.rsplit("/", 1)[-1][:-5].replace("-", " "))))
                        continue
                    p = urlsplit(href)
                    stem = p.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                    pdf_url = href if cls == "pdf" else href[: -len(".html")] + ".pdf"
                    section = _section_for(link, name)
                    if section not in sections:
                        sections.append(section)
                    pk = (group, section)
                    positions[pk] = positions.get(pk, 0) + 1
                    raw = link.text or ""
                    title = clean_link_text(raw) if raw else smart_title(stem.replace("-", " "))
                    if link.tag and link.tag.lower() not in title.lower():
                        title = f"{title} ({link.tag})"
                    placement = Placement(
                        entity_type=etype, entity_slug=slug, entity_name=name, section=section, section_key=slugify(section),
                        position=positions[pk], group=group,
                    )
                    key = host_key(pdf_url)
                    res = by_pdf.get(key)
                    if res is None:
                        meta = parse_exam_slug(stem)
                        kind_ = classify_resource(section, f"{title} {stem}")
                        sslug = slugify(stem)
                        if sslug in used_slugs:
                            sslug = f"{slug}-{sslug}"
                        n = 2
                        base_slug = sslug
                        while sslug in used_slugs:
                            sslug, n = f"{base_slug}-{n}", n + 1
                        used_slugs.add(sslug)
                        language = meta.language
                        if link.tag and not language:
                            language = "Hindi" if "hindi" in link.tag.lower() else "English" if "english" in link.tag.lower() else None
                        res = Resource(
                            site=SITE, source_key=f"{SITE}:{host_key(href).split('/', 1)[1].rsplit('.', 1)[0]}", slug=sslug,
                            kind=kind_, title=title, raw_title=raw or stem, pdf_url=pdf_url,
                            page_url=None if cls == "pdf" else href, year=meta.year, session=meta.session,
                            exam_date=meta.exam_date, language=language,
                            tags=sorted(set(meta.tags + ([link.tag.lower()] if link.tag else []))),
                            flags=[] if meta.year or kind_ in ("syllabus", "notes", "mock_test") else ["no_year"],
                        )
                        by_pdf[key] = res
                    res.placements.append(placement)
                    count += 1
            entities.append(
                Entity(site=SITE, type=etype, slug=slug, name=name, full_name=full_name, url=url, resource_count=count,
                       sections=sections, meta={"pages_fetched": len(seen_pages)})
            )
            if count == 0:
                problems.append({"type": "entity_without_resources", "entity": slug, "url": url})
            log.info("pyqonline: %-34s %5d links, %d pages", f"{kind}/{slug}", count, len(seen_pages))

    if include_universities and not only:
        html = fetcher.get(f"{BASE}/university/")
        if html:
            seen: set[str] = set()
            for link in parse_listing(html, f"{BASE}/university/").links:
                p = urlsplit(link.href)
                if not link.in_button or p.netloc.lower() in HOSTS or not link.text:
                    continue
                slug = slugify(p.netloc.removeprefix("www.").split(".")[0] + ("-" + p.path.strip("/").removesuffix(".html") if p.path.strip("/") else ""))
                if slug in seen:
                    continue
                seen.add(slug)
                entities.append(Entity(site=SITE, type="university", slug=slug, name=smart_title(link.text.lower()), url=link.href,
                                       meta={"external": True, "label": link.text}))
    resources = list(by_pdf.values())
    for r in resources:
        if "no_year" in r.flags:
            problems.append({"type": "no_year", "key": r.source_key, "title": r.raw_title})
    return entities, resources, problems


def _unused(u: str) -> str:  # keeps urljoin imported for relative hrefs in future sub-page handling
    return urljoin(BASE, u)
