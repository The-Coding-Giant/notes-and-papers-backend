from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

RightsT = Literal["owned", "permitted", "link_only", "unknown"] | str
StatusT = Literal["pending_review", "published", "unpublished", "rejected"] | str
KindT = str


class SeoInspectIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class AdminPaper(BaseModel):
    id: uuid.UUID
    slug: str
    title: str
    status: StatusT
    confidence: float | None
    year: int | None
    session: str | None
    paper_code: str | None
    kind: KindT
    course_id: uuid.UUID | None
    course_name: str | None
    term_id: uuid.UUID | None
    term_slug: str | None
    subject_id: uuid.UUID | None
    subject_name: str | None
    source_id: uuid.UUID | None
    source_name: str | None
    source_url: str
    original_pdf_url: str | None
    has_file: bool
    preview_url: str | None = None
    rights_status: RightsT
    missing_from_source: bool
    download_count: int = 0  # Legacy API field. Download counts are no longer collected.
    meta_title: str | None
    meta_description: str | None
    content_excerpt: str | None = None
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None


class PaperPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    slug: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    course_id: uuid.UUID | None = None
    term_id: uuid.UUID | None = None
    subject_id: uuid.UUID | None = None
    year: int | None = Field(default=None, ge=1950, le=2100)
    session: str | None = Field(default=None, max_length=60)
    paper_code: str | None = Field(default=None, max_length=40)
    kind: KindT | None = None
    rights_status: RightsT | None = None
    meta_title: str | None = Field(default=None, max_length=70)
    meta_description: str | None = Field(default=None, max_length=170)


class BulkAction(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    action: Literal["publish", "unpublish", "reject"]


class MergeIn(BaseModel):
    into_id: uuid.UUID


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    adapter: str = Field(min_length=1, max_length=40)
    base_url: str = Field(min_length=1, max_length=500)
    enabled: bool = False
    rights_status: RightsT = "unknown"
    respect_robots: bool = True
    permission_note: str | None = Field(default=None, max_length=1000)
    permission_confirmed: bool = False
    schedule_cron: str = "0 2 * * *"
    rate_per_sec: float = Field(default=2, gt=0, le=20)
    config: dict[str, Any] = Field(default_factory=dict)


class SourcePatch(BaseModel):
    name: str | None = None
    base_url: str | None = None
    enabled: bool | None = None
    rights_status: RightsT | None = None
    respect_robots: bool | None = None
    permission_note: str | None = Field(default=None, max_length=1000)
    permission_confirmed: bool = False
    schedule_cron: str | None = None
    rate_per_sec: float | None = Field(default=None, gt=0, le=20)
    config: dict[str, Any] | None = None


class SourceOut(BaseModel):
    id: uuid.UUID
    name: str
    adapter: str
    base_url: str
    enabled: bool
    rights_status: RightsT
    respect_robots: bool
    permission_note: str | None
    schedule_cron: str
    rate_per_sec: float
    config: dict[str, Any]
    last_run_at: datetime | None
    last_run_status: str | None = None


class RunOut(BaseModel):
    id: uuid.UUID
    source_id: uuid.UUID
    source_name: str | None = None
    status: str
    trigger: str
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    pages_crawled: int
    new_count: int
    changed_count: int
    removed_count: int
    failed_count: int
    bytes_stored: int
    error: str | None
    duration_seconds: float | None = None


class RunDetail(RunOut):
    log: list[dict[str, Any]]


class RunNowOut(BaseModel):
    run_id: uuid.UUID
    job_id: uuid.UUID
    dispatched: bool


class ReportOut(BaseModel):
    id: uuid.UUID
    paper_id: uuid.UUID | None
    paper_slug: str | None
    reason: str | None
    details: str | None
    email: str | None
    status: str
    created_at: datetime


class ReportPatch(BaseModel):
    status: Literal["open", "resolved", "dismissed"]
    unpublish_paper: bool = False
    reply: str | None = None


class UserOut(BaseModel):
    id: uuid.UUID
    display_name: str | None
    email: str | None = None
    role: Literal["user", "moderator", "admin"]
    is_banned: bool
    created_at: datetime


class UserDetail(UserOut):
    """Everything on a user's profile (never the password), plus a couple of counts."""

    avatar: str | None = None
    phone: str | None = None
    college: str | None = None
    state: str | None = None
    city: str | None = None
    course: str | None = None
    bookmark_count: int = 0
    note_count: int = 0


class UserPatch(BaseModel):
    role: Literal["user", "moderator", "admin"] | None = None
    is_banned: bool | None = None


class CoursePatch(BaseModel):
    name: str | None = None
    description: str | None = None
    level: Literal["UG", "PG", "DIPLOMA", "OTHER"] | None = None
    aliases: list[str] | None = None


class SubjectPatch(BaseModel):
    name: str | None = None
    paper_code: str | None = None
    aliases: list[str] | None = None


class SubjectIn(BaseModel):
    term_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    paper_code: str | None = None


class AuditOut(BaseModel):
    id: int
    actor_id: uuid.UUID | None
    action: str
    entity: str | None
    entity_id: str | None
    diff: dict[str, Any] | None
    created_at: datetime


class AdminChatMessageOut(BaseModel):
    id: uuid.UUID
    sender: Literal["guest", "admin"]
    text: str
    created_at: datetime


class AdminChatSummaryOut(BaseModel):
    id: uuid.UUID
    guest_key: str
    guest_name: str | None
    guest_email: str | None
    unread_by_admin: int
    last_message_text: str | None
    last_message_sender: str | None
    last_message_at: datetime
    created_at: datetime


class AdminChatDetailOut(AdminChatSummaryOut):
    messages: list[AdminChatMessageOut]


class AdminChatReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text", mode="before")
    @classmethod
    def strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class AdminChatUnreadCountOut(BaseModel):
    unread_conversations: int
    unread_messages: int
