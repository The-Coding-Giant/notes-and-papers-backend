"""The normalized scrape format (documented in data/README.md). One JSON object per resource, one file per site."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Placement:
    """Where a resource is listed: a course section on uoronline, or an exam/board section on pyqonline."""

    entity_type: str  # course | exam | board
    entity_slug: str
    entity_name: str
    section: str  # the heading text on the site, e.g. "BCA 1 SEMESTER PAPERS"
    section_key: str  # slug of the section, e.g. "bca-1-semester-papers"
    position: int  # order inside the section on the site
    group: str | None = None  # sub-page title (e.g. UPSC "Civil Services Examination (CSE)")
    term_kind: str | None = None  # part | semester | year (courses only)
    term_number: int | None = None


@dataclass
class Resource:
    site: str  # uoronline | pyqonline
    source_key: str  # stable identity: "<site>:<path without extension>"
    slug: str  # url-safe, unique per site
    kind: str  # question_paper | mock_test | syllabus | notes | answer_key | solution
    title: str  # clean human title
    raw_title: str  # the link text exactly as the site shows it
    pdf_url: str  # DIRECT link to the PDF on the source site (what downloads redirect to)
    page_url: str | None  # the HTML page that wraps the PDF, when there is one
    placements: list[Placement] = field(default_factory=list)
    year: int | None = None
    session: str | None = None  # Dec, Jun, May ...
    exam_date: str | None = None  # ISO date when the name carries one
    language: str | None = None
    subject: str | None = None  # courses only
    paper_code: str | None = None
    tags: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)  # parser warnings, e.g. no_subject, no_year
    pdf_checked: dict[str, Any] | None = None  # filled by --verify-pdfs: {ok, status, size}


@dataclass
class Entity:
    site: str
    type: str  # course | exam | board | university
    slug: str
    name: str
    url: str
    full_name: str | None = None
    parent_slug: str | None = None
    resource_count: int = 0
    sections: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def to_dict(obj: Any) -> dict:
    return asdict(obj)
