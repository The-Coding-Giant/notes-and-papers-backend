"""Add GIN trigram index on papers.section for indexed search UNIONs

Revision ID: 0011
Revises: 0010
"""
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("create index if not exists papers_section_trgm on papers using gin (section gin_trgm_ops)")


def downgrade() -> None:
    op.execute("drop index if exists papers_section_trgm")
