"""Response models for the public API. Field names/shapes mirror the frontend's src/lib/api/types.ts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

T = TypeVar("T")

PaperKind = Literal["question_paper", "solution", "syllabus", "notes", "mock_test", "answer_key"]
RightsStatusT = Literal["owned", "permitted", "link_only", "unknown"]
TermKindT = Literal["part", "semester", "year"]


class Paginated(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    size: int


class PaperSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    slug: str
    title: str
    year: int | None
    session: str | None
    paper_code: str | None
    kind: PaperKind
    course_name: str | None
    course_slug: str | None
    term_kind: TermKindT | None
    term_number: int | None
    term_slug: str | None
    subject_name: str | None
    subject_slug: str | None
    university_slug: str | None = None
    university_name: str | None = None
    exam_name: str | None = None
    exam_slug: str | None = None
    section: str | None = None
    language: str | None = None
    thumbnail_url: str | None
    updated_at: datetime


class PaperDetail(PaperSummary):
    meta_title: str | None
    meta_description: str | None
    meta_keywords: list[str] = []
    pdf_pages: int | None = None
    pdf_size_bytes: int | None = None
    file_available: bool = False  # our own copy is stored: the PDF can be previewed and downloaded
    content_excerpt: str | None
    rights_status: RightsStatusT
    pages: int | None
    download_count: int = 0  # Legacy API field. Download counts are no longer collected.
    view_count: int
    published_at: datetime | None
    related: list[PaperSummary]
    other_years: list[PaperSummary]
    article: dict | None = None  # the written overview (about, pattern, topics, tips, faqs), when one exists
    source_site: str | None = None  # where the paper was first published, e.g. "www.rtuonline.com"
    source_url: str | None = None  # that site's home page
    indexable: bool = True  # False for pages that are only a title and a download button (the frontend marks them noindex)


class TermSummary(BaseModel):
    slug: str
    kind: TermKindT
    number: int
    paper_count: int
    subject_count: int


class CourseSummary(BaseModel):
    slug: str
    name: str
    level: str | None
    scheme: str | None
    description: str | None
    paper_count: int


class TopCourse(BaseModel):
    slug: str
    name: str
    paper_count: int


class UniversityListItem(BaseModel):
    slug: str
    name: str
    website: str | None
    description: str | None
    paper_count: int
    course_count: int = 0
    top_courses: list[TopCourse] = []


class UniversityDetail(UniversityListItem):
    courses: list[CourseSummary]


class CourseDetail(CourseSummary):
    university_slug: str
    university_name: str
    year_min: int | None
    year_max: int | None
    terms: list[TermSummary]


class SubjectSummary(BaseModel):
    slug: str
    name: str
    paper_code: str | None
    paper_count: int
    year_min: int | None
    year_max: int | None


class NameSlug(BaseModel):
    slug: str
    name: str


class TermDetail(BaseModel):
    university: NameSlug
    course: NameSlug
    term: TermSummary
    paper_count: int
    year_min: int | None
    year_max: int | None
    subjects: list[SubjectSummary]


class SubjectDetail(BaseModel):
    university: NameSlug
    course: NameSlug
    term: TermSummary
    subject: SubjectSummary
    papers: list[PaperSummary]


class FacetBucket(BaseModel):
    value: str
    label: str
    count: int


class Facets(BaseModel):
    exams: list[FacetBucket] = []
    courses: list[FacetBucket]
    years: list[FacetBucket]
    kinds: list[FacetBucket]


class SearchResponse(Paginated[PaperSummary]):
    facets: Facets
    suggestions: list[str]


class SitemapEntry(BaseModel):
    path: str
    lastmod: datetime


class SitemapPage(BaseModel):
    items: list[SitemapEntry]
    total_pages: int


class ReportIn(BaseModel):
    reason: Literal["broken", "wrong", "takedown", "other"]
    email: EmailStr
    details: str = Field(min_length=1, max_length=500)
    paper_slug: str | None = Field(default=None, max_length=300)


class ReportOut(BaseModel):
    id: str
    status: str


class RedirectOut(BaseModel):
    new_slug: str
    entity: str


class CatalogTerm(BaseModel):
    id: str
    slug: str
    kind: TermKindT
    number: int


class CatalogCourse(BaseModel):
    id: str
    slug: str
    name: str
    level: str | None
    terms: list[CatalogTerm]


class NoteSummary(BaseModel):
    slug: str
    title: str
    description: str | None
    course_name: str | None
    course_slug: str | None
    term_slug: str | None
    subject_name: str | None
    created_at: datetime


class ContactIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    email: EmailStr
    message: str = Field(min_length=1, max_length=1000)
    reason: str | None = Field(default="support_chat", max_length=50)

    @field_validator("message", mode="before")
    @classmethod
    def strip_message(cls, value):
        return value.strip() if isinstance(value, str) else value


class UserSupportMessage(BaseModel):
    id: uuid.UUID
    reason: str
    details: str
    status: str
    created_at: datetime


class ChatMessageOut(BaseModel):
    id: uuid.UUID
    sender: Literal["guest", "admin"]
    text: str
    created_at: datetime


class GuestChatStateOut(BaseModel):
    """Authenticated account chat; legacy guest_* response names remain compatible."""

    conversation_id: uuid.UUID | None = None
    guest_name: str | None = None
    guest_email: str | None = None
    unread_by_guest: int = 0
    messages: list[ChatMessageOut] = []


class GuestSendMessageIn(BaseModel):
    """Identity is supplied exclusively by the authenticated account."""

    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text", mode="before")
    @classmethod
    def strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class ExamSummary(BaseModel):
    slug: str
    name: str
    kind: Literal["exam", "board", "university_site"]
    source_url: str | None
    paper_count: int
    year_min: int | None
    year_max: int | None


class ExamSection(BaseModel):
    name: str
    paper_count: int
    papers: list[PaperSummary]


class ExamDetail(ExamSummary):
    sections: list[ExamSection]
