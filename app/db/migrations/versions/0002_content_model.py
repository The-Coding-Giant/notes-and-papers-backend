"""exams/boards, multi-placement listings, analytics events, own-JWT auth columns

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

STATEMENTS = [
    "alter type term_kind add value if not exists 'year'",
    """create table exams (
        id uuid primary key default gen_random_uuid(), slug text unique not null, name text not null,
        kind text not null default 'exam' check (kind in ('exam','board','university_site')),
        source_url text, description text, aliases text[] default '{}', created_at timestamptz default now())""",
    "alter table papers add column exam_id uuid references exams",
    "alter table papers add column section text",
    "alter table papers add column language text",
    "alter table papers add column exam_date date",
    "alter table papers add column tags text[] default '{}'",
    "alter table papers drop constraint papers_kind_check",
    """alter table papers add constraint papers_kind_check check (
        kind in ('question_paper','solution','syllabus','notes','mock_test','answer_key'))""",
    "create index papers_exam_idx on papers (exam_id) where exam_id is not null",
    "create index papers_year_idx on papers (year)",
    """create table paper_listings (
        id bigserial primary key,
        paper_id uuid not null references papers on delete cascade,
        course_id uuid references courses, exam_id uuid references exams,
        term_id uuid references terms, subject_id uuid references subjects,
        section text not null default '', position int not null default 0)""",
    "create unique index paper_listings_uq on paper_listings (paper_id, coalesce(course_id, exam_id), section)",
    "create index paper_listings_course_idx on paper_listings (course_id, term_id)",
    "create index paper_listings_exam_idx on paper_listings (exam_id, section, position)",
    """create table events (
        id bigserial primary key, type text not null, path text, paper_id uuid, user_id uuid,
        query text, meta jsonb, session_id text, created_at timestamptz default now())""",
    "create index events_type_time_idx on events (type, created_at desc)",
    "alter table profiles add column email text",
    "alter table profiles add column password_hash text",
    "create unique index profiles_email_uq on profiles (lower(email))",
    """create table refresh_tokens (
        id uuid primary key default gen_random_uuid(), user_id uuid not null references profiles on delete cascade,
        token_hash text unique not null, expires_at timestamptz not null, revoked_at timestamptz,
        created_at timestamptz default now())""",
]


def upgrade() -> None:
    for stmt in STATEMENTS:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in (
        "drop table refresh_tokens",
        "drop table events",
        "drop table paper_listings",
        "alter table papers drop column exam_id, drop column section, drop column language, "
        "drop column exam_date, drop column tags",
        "drop table exams",
    ):
        op.execute(stmt)
