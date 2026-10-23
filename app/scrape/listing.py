"""Generic extractor for the sites' listing pages.

Two page templates exist:
  1. classic: <h3>SECTION</h3> followed by <a href="...pdf|html">LABEL</a><br> lines
  2. new:     a JS array  let pyqData = [ { url: "papers/x.pdf", title: "X", tag: "English Medium" }, ... ]
Both are handled here, plus the heading text that names each section.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

NAV_HEADINGS = {
    "select", "select course", "categories", "competitive exams", "school level exam", "college level exam",
    "follow us", "sponsored by", "contact us", "pyq", "pyq group", "semester system", "yearly system",
    "पेपर्स भेजो & रुपये कमाओ", "पेपर्स भेजो &amp; रुपये कमाओ", "uor question papers", "uor question paper",
}


@dataclass
class Link:
    href: str  # absolute
    text: str
    heading: str  # nearest preceding real heading
    in_button: bool = False
    origin: str = "anchor"  # "anchor" | "js:<arrayName>"
    tag: str | None = None


@dataclass
class Listing:
    url: str
    links: list[Link] = field(default_factory=list)
    headings: list[str] = field(default_factory=list)
    title: str | None = None


class _Parser(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.links: list[Link] = []
        self.headings: list[str] = []
        self.title: str | None = None
        self._heading = ""
        self._h_buf: list[str] | None = None
        self._h_tag = ""
        self._a: dict | None = None
        self._in_title = False
        self._scripts: list[str] = []
        self._in_script = False
        self._script_buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag in ("h1", "h2", "h3", "h4"):
            self._h_tag, self._h_buf = tag, []
        elif tag == "a" and a.get("href"):
            self._a = {"href": a["href"], "buf": [], "button": False}
        elif tag == "button" and self._a is not None:
            self._a["button"] = True
        elif tag == "title":
            self._in_title = True
        elif tag == "script" and "src" not in a:
            self._in_script, self._script_buf = True, []

    def handle_endtag(self, tag):
        if tag == self._h_tag and self._h_buf is not None:
            text = " ".join("".join(self._h_buf).split())
            self._h_buf, self._h_tag = None, ""
            if text and text.lower() not in NAV_HEADINGS and text != "\xa0":
                self._heading = text
                self.headings.append(text)
        elif tag == "a" and self._a is not None:
            a, self._a = self._a, None
            self.links.append(
                Link(urljoin(self.base, a["href"].strip()), " ".join("".join(a["buf"]).split()), self._heading, a["button"])
            )
        elif tag == "title":
            self._in_title = False
        elif tag == "script" and self._in_script:
            self._in_script = False
            self._scripts.append("".join(self._script_buf))

    def handle_data(self, data):
        if self._h_buf is not None:
            self._h_buf.append(data)
        if self._a is not None:
            self._a["buf"].append(data)
        if self._in_title and self.title is None:
            self.title = data.strip() or None
        if self._in_script:
            self._script_buf.append(data)


_ARRAY_RE = re.compile(r"(?:let|const|var)\s+(\w+)\s*=\s*\[", re.S)
_OBJ_RE = re.compile(r"\{[^{}]*?\burl\s*:\s*[\"']([^\"']+)[\"'][^{}]*?\}", re.S)
_FIELD_RE = {k: re.compile(rf"\b{k}\s*:\s*[\"']([^\"']*)[\"']") for k in ("title", "tag")}


def _js_arrays(script: str, base: str, heading: str) -> list[Link]:
    out: list[Link] = []
    for m in _ARRAY_RE.finditer(script):
        name = m.group(1)
        # the array ends at the first "];" after its start
        end = script.find("];", m.end())
        block = script[m.end() : end if end != -1 else len(script)]
        label = re.sub(r"(?<!^)([A-Z])", r" \1", re.sub(r"(Data|List|Array)$", "", name)).strip().upper() or name.upper()
        for o in _OBJ_RE.finditer(block):
            obj = o.group(0)
            fields = {k: (r.search(obj).group(1) if r.search(obj) else None) for k, r in _FIELD_RE.items()}
            out.append(
                Link(urljoin(base, o.group(1).strip()), fields["title"] or "", heading or label, False, f"js:{name}", fields["tag"])
            )
    return out


def parse_listing(html: str, url: str) -> Listing:
    p = _Parser(url)
    p.feed(html)
    p.close()
    listing = Listing(url=url, links=p.links, headings=p.headings, title=p.title)
    # JS data arrays: attach the last real heading as a fallback, array name as the section when there is none
    for script in p._scripts:
        listing.links.extend(_js_arrays(script, url, ""))
    return listing


def host_key(url: str) -> str:
    """Normalise www/no-www and scheme so the same resource is never counted twice."""
    s = urlsplit(url)
    host = s.netloc.lower().removeprefix("www.")
    return f"{host}{s.path}"
