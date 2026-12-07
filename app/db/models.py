"""ORM models. The authoritative DDL is the Alembic migration (docs/projectflow.md section 6);
these mirror it for queries. Keep both in sync (tests/test_schema.py checks the tables exist)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates


class Base(DeclarativeBase):
    pass


def pg_enum(cls: type[enum.Enum], name: str) -> Enum:
    return Enum(cls, name=name, values_callable=lambda e: [m.value for m in e], create_type=False)


class RightsStatus(str, enum.Enum):
    owned = "owned"
    permitted = "permitted"
    link_only = "link_only"
    unknown = "unknown"


class PaperStatus(str, enum.Enum):
    pending_review = "pending_review"
    published = "published"
    unpublished = "unpublished"
    rejected = "rejected"


class UserRole(str, enum.Enum):
    user = "user"
    moderator = "moderator"
    admin = "admin"


class RunStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    partial = "partial"
    failed = "failed"
    cancelled = "cancelled"


class SchemeKind(str, enum.Enum):
    annual = "annual"
    semester = "semester"


class TermKind(str, enum.Enum):
    part = "part"
    semester = "semester"
    year = "year"


def uuid_pk():
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))


def _now():
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class University(Base):
    __tablename__ = "universities"
    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    website: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    courses: Mapped[list[Course]] = relationship(back_populates="university")


class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (UniqueConstraint("university_id", "slug"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    university_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("universities.id"))
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text)
    level: Mapped[str | None] = mapped_column(Text)
    scheme: Mapped[SchemeKind | None] = mapped_column(pg_enum(SchemeKind, "scheme_kind"))
    description: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    university: Mapped[University] = relationship(back_populates="courses")
    terms: Mapped[list[Term]] = relationship(back_populates="course")


class Term(Base):
    __tablename__ = "terms"
    __table_args__ = (UniqueConstraint("course_id", "slug"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"))
    kind: Mapped[TermKind] = mapped_column(pg_enum(TermKind, "term_kind"))
    number: Mapped[int] = mapped_column(Integer)
    slug: Mapped[str] = mapped_column(Text)
    course: Mapped[Course] = relationship(back_populates="terms")


class Subject(Base):
    __tablename__ = "subjects"
    __table_args__ = (UniqueConstraint("term_id", "slug"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    term_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("terms.id"))
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text)
    paper_code: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    term: Mapped[Term] = relationship()


class Exam(Base):
    """A competitive exam, school board, or sister university site that groups papers outside the course tree."""

    __tablename__ = "exams"
    id: Mapped[uuid.UUID] = uuid_pk()
    slug: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text, server_default=text("'exam'"))
    source_url: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    created_at: Mapped[datetime] = _now()


class Source(Base):
    __tablename__ = "sources"
    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(Text)
    adapter: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    rights_status: Mapped[RightsStatus] = mapped_column(
        pg_enum(RightsStatus, "rights_status"), server_default=text("'unknown'")
    )
    respect_robots: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    permission_note: Mapped[str | None] = mapped_column(Text)
    schedule_cron: Mapped[str] = mapped_column(Text, server_default=text("'0 2 * * *'"))
    rate_per_sec: Mapped[float] = mapped_column(Numeric, server_default=text("2"))
    config: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class File(Base):
    __tablename__ = "files"
    id: Mapped[uuid.UUID] = uuid_pk()
    sha256: Mapped[str] = mapped_column(Text, unique=True)
    r2_key: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    pages: Mapped[int | None] = mapped_column(Integer)
    mime: Mapped[str] = mapped_column(Text, server_default=text("'application/pdf'"))
    thumbnail_key: Mapped[str | None] = mapped_column(Text)
    text_extracted: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    backup_telegram_file_id: Mapped[str | None] = mapped_column(Text)
    backup_telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    backup_drive_file_id: Mapped[str | None] = mapped_column(Text)
    needs_covers: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))  # covers are added when served
    # A finished copy (with covers) is also kept in the NEW bucket, under the same key, and is tried first when served.
    in_new_bucket: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    in_third_bucket: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


# The extracted text of a paper feeds the search column. Only the start of a paper (subject, exam, instructions, first
# questions) is useful for search, and the database has a small free quota, so no more than this is stored.
CONTENT_TEXT_LIMIT = 3000


class Paper(Base):
    __tablename__ = "papers"
    __table_args__ = (
        UniqueConstraint("source_id", "source_url"),
        CheckConstraint(
            "kind in ('question_paper','solution','syllabus','notes','mock_test','answer_key')", name="papers_kind_check"
        ),
    )
    id: Mapped[uuid.UUID] = uuid_pk()
    subject_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("subjects.id"))
    course_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("courses.id"))
    term_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("terms.id"))
    exam_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("exams.id"))
    section: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text)
    exam_date: Mapped[datetime | None] = mapped_column(Date)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    source_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sources.id"))
    source_url: Mapped[str] = mapped_column(Text)
    original_pdf_url: Mapped[str | None] = mapped_column(Text)
    file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("files.id"))
    title: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    year: Mapped[int | None] = mapped_column(Integer)
    session: Mapped[str | None] = mapped_column(Text)
    paper_code: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text, server_default=text("'question_paper'"))
    rights_status: Mapped[RightsStatus] = mapped_column(
        pg_enum(RightsStatus, "rights_status"), server_default=text("'unknown'")
    )
    status: Mapped[PaperStatus] = mapped_column(
        pg_enum(PaperStatus, "paper_status"), server_default=text("'pending_review'")
    )
    confidence: Mapped[float | None] = mapped_column(Numeric)
    content_text: Mapped[str | None] = mapped_column(Text)
    meta_title: Mapped[str | None] = mapped_column(Text)
    meta_description: Mapped[str | None] = mapped_column(Text)
    meta_keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    source_hash: Mapped[str | None] = mapped_column(Text)
    download_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    view_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Added beyond the spec's column list: stage 3 "flag, never delete".
    missing_from_source: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Set when the PDF was downloaded, watermark-replaced, given cover pages and stored (python -m app.cli brand).
    branded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    brand_info: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('simple', coalesce(title,'')),'A') || "
            "setweight(to_tsvector('simple', coalesce(content_text,'')),'C')",
            persisted=True,
        ),
    )

    @validates("content_text")
    def _cap_content_text(self, _key: str, value: str | None) -> str | None:
        return value[:CONTENT_TEXT_LIMIT] if value else value

    subject: Mapped[Subject | None] = relationship()
    course: Mapped[Course | None] = relationship()
    term: Mapped[Term | None] = relationship()
    exam: Mapped[Exam | None] = relationship()
    source: Mapped[Source | None] = relationship()
    file: Mapped[File | None] = relationship()


class PaperListing(Base):
    """One place a paper is listed on the source site (a paper can sit under BA, BSc and BCom at once)."""

    __tablename__ = "paper_listings"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    course_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("courses.id"))
    exam_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("exams.id"))
    term_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("terms.id"))
    subject_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("subjects.id"))
    section: Mapped[str] = mapped_column(Text, server_default=text("''"))
    position: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(Text)
    path: Mapped[str | None] = mapped_column(Text)
    paper_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    query: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict | None] = mapped_column(JSONB)
    session_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class SlugRedirect(Base):
    """docs/projectflow.md section 10: renamed slugs 301 to the new one."""

    __tablename__ = "slug_redirects"
    old_slug: Mapped[str] = mapped_column(Text, primary_key=True)
    entity: Mapped[str] = mapped_column(Text, primary_key=True)  # paper | subject | course | term
    new_slug: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class Note(Base):
    __tablename__ = "notes"
    id: Mapped[uuid.UUID] = uuid_pk()
    subject_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("subjects.id"))
    title: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("files.id"))
    author_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[PaperStatus] = mapped_column(
        pg_enum(PaperStatus, "paper_status"), server_default=text("'pending_review'")
    )
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class CrawlRun(Base):
    __tablename__ = "crawl_runs"
    id: Mapped[uuid.UUID] = uuid_pk()
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sources.id"))
    status: Mapped[RunStatus] = mapped_column(pg_enum(RunStatus, "run_status"), server_default=text("'queued'"))
    trigger: Mapped[str] = mapped_column(Text, server_default=text("'schedule'"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pages_crawled: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    new_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    changed_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    removed_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    failed_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    bytes_stored: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text)
    log: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # Added beyond the spec: lets the UI show "queued by <admin>" and lets a run be started with --force.
    created_at: Mapped[datetime] = _now()


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[uuid.UUID] = uuid_pk()
    type: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    status: Mapped[RunStatus] = mapped_column(pg_enum(RunStatus, "run_status"), server_default=text("'queued'"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    run_after: Mapped[datetime] = _now()
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _now()
    last_error: Mapped[str | None] = mapped_column(Text)


class Profile(Base):
    __tablename__ = "profiles"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    password_hash: Mapped[str | None] = mapped_column(Text)
    avatar: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    college: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    course: Mapped[str | None] = mapped_column(Text)
    role: Mapped[UserRole] = mapped_column(pg_enum(UserRole, "user_role"), server_default=text("'user'"))
    is_banned: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = _now()


class Bookmark(Base):
    __tablename__ = "bookmarks"
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id"), primary_key=True)
    created_at: Mapped[datetime] = _now()


class Download(Base):
    __tablename__ = "downloads"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id"))
    created_at: Mapped[datetime] = _now()
    ip_hash: Mapped[str | None] = mapped_column(Text)


class SearchLog(Base):
    __tablename__ = "search_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    query: Mapped[str | None] = mapped_column(Text)
    filters: Mapped[dict | None] = mapped_column(JSONB)
    results_count: Mapped[int | None] = mapped_column(Integer)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _now()


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[uuid.UUID] = uuid_pk()
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id"))
    reason: Mapped[str | None] = mapped_column(Text)
    details: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    created_at: Mapped[datetime] = _now()


class SeoPage(Base):
    __tablename__ = "seo_pages"
    url: Mapped[str] = mapped_column(Text, primary_key=True)
    page_type: Mapped[str | None] = mapped_column(Text)
    indexed: Mapped[bool | None] = mapped_column(Boolean)
    last_checked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    clicks: Mapped[int | None] = mapped_column(Integer)
    impressions: Mapped[int | None] = mapped_column(Integer)
    ctr: Mapped[float | None] = mapped_column(Numeric)
    position: Mapped[float | None] = mapped_column(Numeric)
    issues: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))


class PaperContent(Base):
    """The written overview of one paper (see app/outreach/paper_articles.py). One row per paper; deleting it just hides the text."""

    __tablename__ = "paper_content"
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True)
    content: Mapped[dict] = mapped_column(JSONB)
    facts_hash: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSONB)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(Text)
    entity: Mapped[str | None] = mapped_column(Text)
    entity_id: Mapped[str | None] = mapped_column(Text)
    diff: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()


class ChatConversation(Base):
    """Single 1-on-1 support chat conversation per unique user/guest."""

    __tablename__ = "chat_conversations"
    id: Mapped[uuid.UUID] = uuid_pk()
    guest_key: Mapped[str] = mapped_column(Text, unique=True)
    guest_name: Mapped[str | None] = mapped_column(Text)
    guest_email: Mapped[str | None] = mapped_column(Text)
    unread_by_admin: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    unread_by_guest: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_message_text: Mapped[str | None] = mapped_column(Text)
    last_message_sender: Mapped[str | None] = mapped_column(Text)
    last_message_at: Mapped[datetime] = _now()
    created_at: Mapped[datetime] = _now()

    messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="ChatMessage.created_at.asc()",
    )


class ChatMessage(Base):
    """Individual chat message inside a 1-on-1 ChatConversation."""

    __tablename__ = "chat_messages"
    __table_args__ = (CheckConstraint("sender in ('guest','admin')", name="chat_messages_sender_check"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chat_conversations.id", ondelete="CASCADE"))
    sender: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()

    conversation: Mapped[ChatConversation] = relationship(back_populates="messages")
