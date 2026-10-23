"""initial schema (docs/projectflow.md section 6)

Revision ID: 0001
Revises:
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = [
    "create extension if not exists pg_trgm",
    "create extension if not exists unaccent",
    "create extension if not exists pgcrypto",
    "create type rights_status as enum ('owned','permitted','link_only','unknown')",
    "create type paper_status  as enum ('pending_review','published','unpublished','rejected')",
    "create type user_role     as enum ('user','moderator','admin')",
    "create type run_status    as enum ('queued','running','succeeded','partial','failed','cancelled')",
    "create type scheme_kind   as enum ('annual','semester')",
    "create type term_kind     as enum ('part','semester')",
    """create table universities (
        id uuid primary key default gen_random_uuid(), name text not null, slug text unique not null,
        website text, description text, created_at timestamptz default now())""",
    """create table courses (
        id uuid primary key default gen_random_uuid(), university_id uuid not null references universities,
        name text not null, slug text not null, level text check (level in ('UG','PG','DIPLOMA','OTHER')),
        scheme scheme_kind, description text, aliases text[] default '{}', unique (university_id, slug))""",
    """create table terms (
        id uuid primary key default gen_random_uuid(), course_id uuid not null references courses,
        kind term_kind not null, number int not null, slug text not null, unique (course_id, slug))""",
    """create table subjects (
        id uuid primary key default gen_random_uuid(), term_id uuid not null references terms,
        name text not null, slug text not null, paper_code text, aliases text[] default '{}',
        unique (term_id, slug))""",
    """create table sources (
        id uuid primary key default gen_random_uuid(), name text not null, adapter text not null,
        base_url text not null, enabled boolean default false, rights_status rights_status default 'unknown',
        respect_robots boolean default true, permission_note text, schedule_cron text default '0 2 * * *',
        rate_per_sec numeric default 2, config jsonb default '{}', last_run_at timestamptz)""",
    """create table files (
        id uuid primary key default gen_random_uuid(), sha256 text unique not null, r2_key text not null,
        size_bytes bigint, pages int, mime text default 'application/pdf', thumbnail_key text,
        text_extracted boolean default false, backup_telegram_file_id text)""",
    """create table papers (
        id uuid primary key default gen_random_uuid(),
        subject_id uuid references subjects, course_id uuid references courses, term_id uuid references terms,
        source_id uuid references sources, source_url text not null, original_pdf_url text,
        file_id uuid references files, title text not null, slug text unique not null,
        year int, session text, paper_code text,
        kind text default 'question_paper' check (kind in ('question_paper','solution','syllabus','notes')),
        rights_status rights_status default 'unknown', status paper_status default 'pending_review',
        confidence numeric, content_text text, meta_title text, meta_description text,
        source_hash text, download_count int default 0, view_count int default 0, published_at timestamptz,
        missing_from_source boolean default false,
        created_at timestamptz default now(), updated_at timestamptz default now(),
        search_vector tsvector generated always as (
          setweight(to_tsvector('simple', coalesce(title,'')),'A') ||
          setweight(to_tsvector('simple', coalesce(content_text,'')),'C')) stored,
        unique (source_id, source_url))""",
    "create index papers_fts on papers using gin (search_vector)",
    "create index papers_title_trgm on papers using gin (title gin_trgm_ops)",
    "create index papers_lookup on papers (subject_id, year desc) where status='published'",
    "create index papers_course_term on papers (course_id, term_id) where status='published'",
    "create index papers_status_published on papers (status, published_at desc)",
    "create index subjects_name_trgm on subjects using gin (name gin_trgm_ops)",
    """create table slug_redirects (
        old_slug text not null, entity text not null, new_slug text not null,
        created_at timestamptz default now(), primary key (old_slug, entity))""",
    """create table notes (
        id uuid primary key default gen_random_uuid(), subject_id uuid references subjects,
        title text not null, slug text unique not null, file_id uuid references files, author_id uuid,
        status paper_status default 'pending_review', description text, created_at timestamptz default now())""",
    """create table crawl_runs (
        id uuid primary key default gen_random_uuid(), source_id uuid not null references sources,
        status run_status default 'queued', trigger text default 'schedule', started_at timestamptz,
        finished_at timestamptz, pages_crawled int default 0, new_count int default 0,
        changed_count int default 0, removed_count int default 0, failed_count int default 0,
        bytes_stored bigint default 0, error text, log jsonb default '[]', created_at timestamptz default now())""",
    "create index crawl_runs_source on crawl_runs (source_id, created_at desc)",
    # Stage 1 "lock": at most one running crawl per source, enforced by the database.
    "create unique index crawl_runs_one_running on crawl_runs (source_id) where status = 'running'",
    """create table jobs (
        id uuid primary key default gen_random_uuid(), type text not null, payload jsonb default '{}',
        status run_status default 'queued', attempts int default 0, run_after timestamptz default now(),
        locked_at timestamptz, created_by uuid, created_at timestamptz default now(), last_error text)""",
    """create table profiles (
        id uuid primary key, display_name text, role user_role default 'user',
        is_banned boolean default false, created_at timestamptz default now())""",
    """create table bookmarks (
        user_id uuid, paper_id uuid references papers, created_at timestamptz default now(),
        primary key (user_id, paper_id))""",
    """create table downloads (
        id bigserial primary key, user_id uuid, paper_id uuid references papers,
        created_at timestamptz default now(), ip_hash text)""",
    "create index downloads_paper on downloads (paper_id, created_at desc)",
    "create index downloads_user on downloads (user_id, created_at desc)",
    """create table search_logs (
        id bigserial primary key, query text, filters jsonb, results_count int, user_id uuid,
        created_at timestamptz default now())""",
    "create index search_logs_created on search_logs (created_at desc)",
    """create table reports (
        id uuid primary key default gen_random_uuid(), paper_id uuid references papers, reason text,
        details text, email text, status text default 'open', created_at timestamptz default now())""",
    """create table seo_pages (
        url text primary key, page_type text, indexed boolean, last_checked timestamptz, clicks int,
        impressions int, ctr numeric, position numeric, issues text[] default '{}')""",
    "create table settings (key text primary key, value jsonb)",
    """create table audit_log (
        id bigserial primary key, actor_id uuid, action text, entity text, entity_id text, diff jsonb,
        created_at timestamptz default now())""",
]

# Row Level Security: profiles, bookmarks, downloads, reports, notes (docs/projectflow.md section 6).
# auth.uid() only exists on Supabase, so this block is a no-op on plain Postgres (local dev, CI).
# The API connects with a privileged role and enforces access in code; RLS protects direct PostgREST access.
RLS = """
do $$
begin
  if exists (select 1 from pg_namespace where nspname = 'auth')
     and exists (select 1 from pg_proc p join pg_namespace n on n.oid = p.pronamespace
                 where n.nspname = 'auth' and p.proname = 'uid') then
    alter table profiles  enable row level security;
    alter table bookmarks enable row level security;
    alter table downloads enable row level security;
    alter table reports   enable row level security;
    alter table notes     enable row level security;
    create policy profiles_own  on profiles  for select using (id = auth.uid());
    create policy bookmarks_own on bookmarks for all    using (user_id = auth.uid()) with check (user_id = auth.uid());
    create policy downloads_own on downloads for select using (user_id = auth.uid());
    create policy notes_read    on notes     for select using (status = 'published' or author_id = auth.uid());
    create policy notes_write   on notes     for insert with check (author_id = auth.uid());
    -- reports: no policy, so no direct access; the API inserts them.
  end if;
end $$;
"""

DROP_ORDER = [
    "audit_log", "settings", "seo_pages", "reports", "search_logs", "downloads", "bookmarks", "profiles",
    "jobs", "crawl_runs", "notes", "slug_redirects", "papers", "files", "sources", "subjects", "terms",
    "courses", "universities",
]


def upgrade() -> None:
    for stmt in STATEMENTS:
        op.execute(stmt)
    op.execute(RLS)


def downgrade() -> None:
    for t in DROP_ORDER:
        op.execute(f"drop table if exists {t} cascade")
    for e in ("term_kind", "scheme_kind", "run_status", "user_role", "paper_status", "rights_status"):
        op.execute(f"drop type if exists {e}")
