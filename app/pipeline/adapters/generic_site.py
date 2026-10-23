"""Configurable site crawler. Ported from the original crawler script, reduced to what the pipeline needs.

Follows every internal link, seeds from sitemaps, respects robots.txt and a polite rate limit, joins a paper
page to its PDF by the shared URL stem (`/papers/x-2026.html` <-> `/papers/x-2026.pdf`), and yields RawPapers.
PDFs are never fetched here (stage 4 does that); only their links are recorded.

source.config keys (all optional):
  paper_url_regex  regex a page URL must match to count as a paper page (default "/papers?/")
  max_pages, max_depth, workers, include[], exclude[], subdomains, use_sitemap
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from html.parser import HTMLParser
from urllib import robotparser
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import requests

from app.pipeline.adapters.base import RawPaper, SourceInfo
from app.pipeline.download import RateLimiter

log = logging.getLogger(__name__)

ASSET_EXT = {
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "rtf", "epub", "csv", "txt", "zip", "rar",
    "7z", "gz", "tar", "apk", "exe", "dmg", "msi", "jpg", "jpeg", "png", "gif", "svg", "webp", "ico", "bmp",
    "avif", "mp3", "mp4", "avi", "mov", "wav", "webm", "mkv", "css", "js", "json", "xml", "rss", "atom",
    "woff", "woff2", "ttf", "eot", "map",
}
TRACKING_PARAM = re.compile(r"^(utm_.*|fbclid|gclid|msclkid|mc_cid|mc_eid)$", re.I)
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SKIP_TEXT = {"script", "style", "noscript", "template"}
CRAWL_RELS = {"next", "prev", "previous", "canonical", "alternate", "amphtml", "first", "last", "up", "index"}
RETRY_STATUS = {429, 500, 502, 503, 504}


# ------------------------------------------------------------------------------------------------ URLs

def normalize_url(url: str) -> str | None:
    """Canonical http(s) URL: no fragment, tracking params or default port. None if unusable."""
    try:
        p = urlsplit(url.strip())
        host = (p.hostname or "").lower()
        port = p.port
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not host:
        return None
    if not HOST_RE.match(host):
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
        if not HOST_RE.match(host):
            return None
    netloc = host if port in (None, 80 if p.scheme == "http" else 443) else f"{host}:{port}"
    path = quote(unquote(p.path), safe="/:@!$&'()*+,;=-._~") or "/"
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING_PARAM.match(k)])
    return urlunsplit((p.scheme, netloc, path, query, ""))


def _netloc_key(netloc: str) -> str:
    return netloc[4:] if netloc.startswith("www.") else netloc


def dedupe_key(url: str) -> str:
    """Page identity: ignores http/https and a leading www."""
    p = urlsplit(url)
    return _netloc_key(p.netloc) + p.path + ("?" + p.query if p.query else "")


def stem_key(url: str) -> str:
    """Identity without file extension, so /papers/x.html and /papers/x.pdf match."""
    k = dedupe_key(url).split("?")[0]
    return k.rsplit(".", 1)[0] if "." in k.rsplit("/", 1)[-1] else k


def asset_ext(url: str) -> str | None:
    last = urlsplit(url).path.rsplit("/", 1)[-1]
    ext = last.rsplit(".", 1)[-1].lower() if "." in last else ""
    return ext if ext in ASSET_EXT else None


# ------------------------------------------------------------------------------------------------ HTML

class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lang = self.base = self.title = None
        self.metas: list[dict] = []
        self.link_tags: list[dict] = []
        self.anchors: list[dict] = []
        self.frames: list[str] = []
        self.headings: list[tuple[int, str]] = []
        self._title: list[str] | None = None
        self._a: dict | None = None
        self._h: tuple[int, list[str]] | None = None
        self._skip = 0

    def _close_a(self) -> None:
        if self._a is not None:
            a, self._a = self._a, None
            if a["href"].strip():
                a["text"] = " ".join("".join(a.pop("buf")).split())
                self.anchors.append(a)

    def _close_h(self) -> None:
        if self._h is not None:
            (level, buf), self._h = self._h, None
            text = " ".join("".join(buf).split())
            if text:
                self.headings.append((level, text))

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = self.lang or a.get("lang")
        elif tag == "title" and self.title is None and self._title is None:
            self._title = []
        elif tag == "base" and self.base is None and a.get("href"):
            self.base = a["href"]
        elif tag == "meta":
            self.metas.append(a)
        elif tag == "link":
            self.link_tags.append(a)
        elif tag == "a":
            self._close_a()
            self._a = {"href": a.get("href", ""), "rel": a.get("rel", "").lower(), "buf": []}
        elif tag == "area" and a.get("href", "").strip():
            self.anchors.append({"href": a["href"], "rel": a.get("rel", "").lower(), "text": a.get("alt", "")})
        elif tag in ("iframe", "frame") and a.get("src", "").strip():
            self.frames.append(a["src"])
        elif tag in HEADINGS:
            self._close_h()
            self._h = (int(tag[1]), [])
        elif tag in SKIP_TEXT:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title" and self._title is not None:
            self.title = " ".join("".join(self._title).split())
            self._title = None
        elif tag == "a":
            self._close_a()
        elif tag in HEADINGS:
            self._close_h()
        elif tag in SKIP_TEXT:
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data):
        if self._skip:
            return
        if self._title is not None:
            self._title.append(data)
            return
        if self._a is not None:
            self._a["buf"].append(data)
        if self._h is not None:
            self._h[1].append(data)

    def finish(self) -> None:
        self.close()
        self._close_a()
        self._close_h()


def extract_page(html: str, page_url: str) -> tuple[dict, list[dict]]:
    """(page data, discovered links). Malformed markup must never kill a crawl."""
    parser = PageParser()
    try:
        parser.feed(html)
        parser.finish()
    except Exception:  # noqa: BLE001
        pass

    named: dict[str, str] = {}
    refresh = None
    for m in parser.metas:
        key = (m.get("name") or m.get("property") or m.get("http-equiv") or m.get("itemprop") or "").strip().lower()
        if not key:
            continue
        content = m.get("content", "").strip()
        named.setdefault(key, content)
        if key == "refresh":
            refresh = content

    base = urljoin(page_url, parser.base) if parser.base else page_url
    links: list[dict] = [
        {"url": urljoin(base, a["href"].strip()), "kind": "a", "text": a["text"], "rel": a["rel"]} for a in parser.anchors
    ]
    links += [{"url": urljoin(base, src.strip()), "kind": "frame", "text": "", "rel": ""} for src in parser.frames]

    canonical = None
    for ln in parser.link_tags:
        rels = set(ln.get("rel", "").lower().split())
        href = ln.get("href", "").strip()
        if not href:
            continue
        full = urljoin(base, href)
        if "canonical" in rels and canonical is None:
            canonical = full
        feed = any(t in ln.get("type", "").lower() for t in ("rss", "atom"))
        if rels & CRAWL_RELS and not feed:
            links.append({"url": full, "kind": "link:" + sorted(rels & CRAWL_RELS)[0], "text": "", "rel": ""})
    if refresh:
        rm = re.search(r"url\s*=\s*['\"]?([^'\";]+)", refresh, re.I)
        if rm:
            links.append({"url": urljoin(base, rm.group(1).strip()), "kind": "meta-refresh", "text": "", "rel": ""})

    data = {
        "title": parser.title,
        "meta_description": named.get("description"),
        "meta_keywords": named.get("keywords"),
        "meta_robots": named.get("robots"),
        "canonical": canonical,
        "lang": parser.lang,
        "og_image": named.get("og:image"),
        "h1": [t for lv, t in parser.headings if lv == 1],
    }
    return data, links


# ------------------------------------------------------------------------------------------------ robots

class RobotsBlocked(Exception):
    pass


class Robots:
    """Per-host robots.txt cache. With ignore=True everything is allowed."""

    def __init__(self, user_agent: str, ignore: bool, session: requests.Session, timeout: float = 30.0):
        self.ua, self.ignore, self.session, self.timeout = user_agent, ignore, session, timeout
        self._cache: dict[str, robotparser.RobotFileParser] = {}
        self._lock = threading.Lock()

    def _load(self, scheme: str, netloc: str) -> robotparser.RobotFileParser:
        rp = robotparser.RobotFileParser()
        try:
            r = self.session.get(f"{scheme}://{netloc}/robots.txt", timeout=self.timeout, headers={"User-Agent": self.ua})
        except requests.RequestException as e:
            raise RuntimeError(f"cannot fetch robots.txt for {netloc}: {e}") from e
        if r.status_code in (401, 403):
            rp.disallow_all = True
        elif r.status_code >= 500:
            raise RuntimeError(f"robots.txt for {netloc} returned HTTP {r.status_code}; refusing to guess")
        elif r.status_code >= 400:
            rp.allow_all = True
        else:
            rp.parse(r.text.splitlines())
        return rp

    def _get(self, url: str) -> robotparser.RobotFileParser:
        p = urlsplit(url)
        with self._lock:
            if p.netloc not in self._cache:
                self._cache[p.netloc] = self._load(p.scheme, p.netloc)
            return self._cache[p.netloc]

    def allowed(self, url: str) -> bool:
        return self.ignore or self._get(url).can_fetch(self.ua, url)

    def crawl_delay(self, url: str) -> float:
        return 0.0 if self.ignore else float(self._get(url).crawl_delay(self.ua) or 0)

    def sitemaps(self, url: str) -> list[str]:
        return [] if self.ignore else list(self._get(url).site_maps() or [])


# ------------------------------------------------------------------------------------------------ crawler

class SiteCrawler:
    def __init__(self, source: SourceInfo):
        cfg = source.config
        self.src = source
        self.start = normalize_url(source.base_url)
        if not self.start:
            raise ValueError(f"not a valid http(s) URL: {source.base_url!r}")
        self.host = urlsplit(self.start).netloc
        self.max_pages = int(cfg.get("max_pages", 0))
        self.max_depth = int(cfg.get("max_depth", 0))
        self.workers = int(cfg.get("workers", 4))
        self.subdomains = bool(cfg.get("subdomains", False))
        self.use_sitemap = bool(cfg.get("use_sitemap", True))
        self.include = [re.compile(p) for p in cfg.get("include", [])]
        self.exclude = [re.compile(p) for p in cfg.get("exclude", [])]
        self.timeout, self.retries, self.max_bytes = 30.0, 3, 10_000_000
        self.stop = threading.Event()
        self._local = threading.local()
        self._limiter = RateLimiter(float(source.rate_per_sec))
        self._scope = {_netloc_key(self.host)}
        self.robots = Robots(source.user_agent, not source.respect_robots, self._session())
        self._delay = 0.0

    # -- http
    def _session(self) -> requests.Session:
        s = getattr(self._local, "s", None)
        if s is None:
            s = self._local.s = requests.Session()
            s.headers.update({"User-Agent": self.src.user_agent, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
            s.max_redirects = 15
        return s

    def _request(self, url: str) -> requests.Response:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            if self.stop.is_set():
                break
            self._limiter.wait(self._delay)
            try:
                r = self._session().get(url, stream=True, timeout=(10, self.timeout), allow_redirects=True)
            except requests.RequestException as e:
                last = e
            else:
                if r.status_code not in RETRY_STATUS or attempt == self.retries:
                    return r
                retry_after = r.headers.get("Retry-After", "")
                r.close()
                last = RuntimeError(f"HTTP {r.status_code}")
                if retry_after.isdigit():
                    time.sleep(min(int(retry_after), 60))
                    continue
            time.sleep(min(2**attempt, 20))
        raise last or RuntimeError("stopped")

    def _in_scope(self, url: str) -> bool:
        p = urlsplit(url)
        if _netloc_key(p.netloc) in self._scope:
            return True
        return self.subdomains and any((p.hostname or "").endswith("." + s.split(":")[0]) for s in self._scope)

    def _wanted(self, url: str) -> bool:
        if self.include and not any(r.search(url) for r in self.include):
            return False
        return not any(r.search(url) for r in self.exclude)

    # -- worker: fetch + parse one page (touches no shared state)
    def _fetch_page(self, url: str, depth: int, parent: str | None) -> dict:
        rec = {"url": url, "depth": depth, "found_on": parent}
        try:
            r = self._request(url)
        except Exception as e:  # noqa: BLE001
            rec.update(status=None, error=f"{type(e).__name__}: {e}"[:300])
            return {"rec": rec, "links": [], "final": url}
        try:
            final = normalize_url(r.url) or url
            ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
            rec.update(status=r.status_code, final_url=final, content_type=ctype)
            if "html" not in ctype and ctype not in ("", "text/plain"):
                return {"rec": rec, "links": [], "final": final}
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) > self.max_bytes:
                    break
            enc = r.encoding if "charset" in r.headers.get("Content-Type", "").lower() else None
            if not enc:
                m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.I)
                enc = m.group(1).decode("ascii") if m else "utf-8"
            try:
                text = body.decode(enc, errors="replace")
            except LookupError:
                text = body.decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            rec.update(status=None, error=f"{type(e).__name__}: {e}"[:300])
            return {"rec": rec, "links": [], "final": url}
        finally:
            r.close()
        if r.status_code >= 400 and not text.strip():
            return {"rec": rec, "links": [], "final": final}
        data, links = extract_page(text.lstrip("﻿"), final)
        rec.update(data)
        return {"rec": rec, "links": links, "final": final}

    def _sitemap_urls(self) -> list[str]:
        if not self.use_sitemap:
            return []
        queue = list(self.robots.sitemaps(self.start))
        origin = f"{urlsplit(self.start).scheme}://{self.host}"
        for guess in ("/sitemap.xml", "/sitemap_index.xml"):
            if origin + guess not in queue:
                queue.append(origin + guess)
        found: list[str] = []
        seen: set[str] = set()
        while queue and len(seen) < 50:
            sm = queue.pop(0)
            if sm in seen:
                continue
            seen.add(sm)
            try:
                if not self.robots.allowed(sm):
                    continue
                r = self._request(sm)
                if r.status_code != 200:
                    r.close()
                    continue
                text = r.content[:20_000_000].decode("utf-8", errors="replace")
                r.close()
            except Exception:  # noqa: BLE001
                continue
            for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text):
                loc = loc.replace("&amp;", "&")
                if loc.lower().endswith((".xml", ".xml.gz")) or "sitemap" in urlsplit(loc).path.lower():
                    queue.append(loc)
                else:
                    found.append(loc)
        return found

    def crawl(self) -> Iterator[dict]:
        """Yield one page record per fetched page (with `links`, `pdf_url`, `pdf_urls`)."""
        self._delay = self.robots.crawl_delay(self.start)
        seen = {dedupe_key(self.start)}
        frontier: deque = deque([(self.start, 0, None)])

        def enqueue(url: str, depth: int, parent) -> None:
            if self.max_depth and depth > self.max_depth:
                return
            n = normalize_url(url)
            if not n or not self._in_scope(n) or asset_ext(n):
                return
            key = dedupe_key(n)
            if key in seen or not self._wanted(n):
                return
            seen.add(key)
            if not self.robots.allowed(n):
                return
            frontier.append((n, depth, parent))

        for u in self._sitemap_urls():
            enqueue(u, 1, "sitemap")

        inflight: dict = {}
        submitted = 0
        with ThreadPoolExecutor(self.workers) as ex:
            while (frontier or inflight) and not self.stop.is_set():
                while frontier and len(inflight) < self.workers * 2:
                    if self.max_pages and submitted >= self.max_pages:
                        frontier.clear()
                        break
                    url, depth, parent = frontier.popleft()
                    inflight[ex.submit(self._fetch_page, url, depth, parent)] = url
                    submitted += 1
                done, _ = wait(inflight, return_when=FIRST_COMPLETED, timeout=1)
                for fut in done:
                    inflight.pop(fut)
                    res = fut.result()
                    rec, links, final = res["rec"], res["links"], res["final"]
                    if rec.get("status") is not None and dedupe_key(final) != dedupe_key(rec["url"]):
                        fk = dedupe_key(final)
                        if not self._in_scope(final) and rec["depth"] == 0:
                            self._scope.add(_netloc_key(urlsplit(final).netloc))
                        if not self._in_scope(final):
                            links = []
                        elif fk in seen:
                            links = []
                            rec["duplicate_redirect"] = True
                        else:
                            seen.add(fk)
                    files: dict[str, str] = {}
                    for ln in links:
                        n = normalize_url(ln["url"])
                        if not n:
                            continue
                        if asset_ext(n):
                            if asset_ext(n) == "pdf":
                                files.setdefault(n, ln["text"][:200])
                        elif self._in_scope(n):
                            enqueue(n, rec["depth"] + 1, final)
                    pdfs = list(files)
                    stem = stem_key(final)
                    primary = next((u for u in pdfs if stem_key(u) == stem), None)
                    if not primary and len(pdfs) == 1 and "/papers/" in final and not urlsplit(final).path.endswith("/"):
                        primary = pdfs[0]
                    rec.update(pdf_url=primary, pdf_urls=pdfs, final=final)
                    yield rec
            self.stop.set()
            for f in inflight:
                f.cancel()


# ------------------------------------------------------------------------------------------------ adapter

def paper_hints(page_url: str) -> dict:
    """slug / year / category derived from the URL path, as in the legacy crawler's papers.csv."""
    path = urlsplit(page_url).path
    slug = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    year = re.search(r"(?<!\d)((?:19|20)\d{2})\s*$", slug)
    segs = [s for s in path.split("/")[:-1] if s and s not in ("papers", "paper")]
    return {"slug": slug, "year": int(year.group(1)) if year else None, "category": "/".join(segs)}


class GenericSiteAdapter:
    name = "generic_site"
    default_paper_regex = r"/papers?/"

    def defaults(self) -> dict:
        return {}

    def _effective(self, source: SourceInfo) -> SourceInfo:
        cfg = {**self.defaults(), **source.config}
        return SourceInfo(**{**source.__dict__, "config": cfg})

    def discover(self, source: SourceInfo, since: datetime | None = None) -> Iterator[RawPaper]:
        source = self._effective(source)
        paper_re = re.compile(source.config.get("paper_url_regex", self.default_paper_regex))
        crawler = SiteCrawler(source)
        for rec in crawler.crawl():
            if rec.get("status") != 200 or not rec.get("pdf_url"):
                continue
            url = rec["url"]
            if not paper_re.search(url) or urlsplit(url).path.endswith("/"):
                continue
            title = rec.get("title") or (rec.get("h1") or [""])[0] or paper_hints(url)["slug"]
            fingerprint = json.dumps(
                [title, rec["pdf_url"], (rec.get("h1") or [None])[0], rec.get("meta_description")], ensure_ascii=False
            )
            yield RawPaper(
                source_url=url,
                title=title.strip(),
                pdf_url=rec["pdf_url"],
                page_meta={
                    k: rec.get(k)
                    for k in ("title", "meta_description", "meta_keywords", "canonical", "og_image", "lang", "h1")
                },
                listing_context={**paper_hints(url), "listing_page": rec.get("found_on")},
                content_hash=hashlib.sha256(fingerprint.encode()).hexdigest()[:32],
            )

    def pdf_allowed(self, source: SourceInfo, url: str) -> bool:
        if not source.respect_robots:
            return True
        robots = self.__dict__.setdefault("_robots", {}).setdefault(
            source.id, Robots(source.user_agent, False, requests.Session())
        )
        try:
            return robots.allowed(url)
        except RuntimeError:
            return False  # cannot read robots.txt: refuse to guess
