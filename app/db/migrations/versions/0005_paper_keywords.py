"""stored SEO keywords per paper

Revision ID: 0005
Revises: 0004
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table papers add column meta_keywords text[] default '{}'")


def downgrade() -> None:
    op.execute("alter table papers drop column meta_keywords")
