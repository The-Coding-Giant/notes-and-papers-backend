"""paper_content: the written overview of a paper (about, exam pattern, topics, tips, FAQs) shown on its page

Revision ID: 0012
Revises: 0011
"""
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "create table if not exists paper_content ("
        "paper_id uuid primary key references papers(id) on delete cascade, "
        "content jsonb not null, facts_hash text not null, model text, "
        "created_at timestamptz not null default now())"
    )


def downgrade() -> None:
    op.execute("drop table if exists paper_content")
