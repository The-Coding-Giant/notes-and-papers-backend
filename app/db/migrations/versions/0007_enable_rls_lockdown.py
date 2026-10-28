"""Enable RLS and revoke anon/authenticated privileges on all public tables

Revision ID: 0007
Revises: 0006
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

TABLES = [
    "alembic_version", "audit_log", "courses", "crawl_runs", "events",
    "exams", "files", "jobs", "paper_listings", "papers", "refresh_tokens",
    "search_logs", "seo_pages", "settings", "slug_redirects", "sources",
    "subjects", "terms", "universities", "bookmarks", "downloads",
    "notes", "profiles", "reports"
]


def upgrade() -> None:
    for t in TABLES:
        op.execute(f"ALTER TABLE IF EXISTS public.{t} ENABLE ROW LEVEL SECURITY;")
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;")
    op.execute("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;")
    op.execute("REVOKE ALL ON ALL ROUTINES IN SCHEMA public FROM anon, authenticated;")
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;")
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;")
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON ROUTINES FROM anon, authenticated;")


def downgrade() -> None:
    pass

