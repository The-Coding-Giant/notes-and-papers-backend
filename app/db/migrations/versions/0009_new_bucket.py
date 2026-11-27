"""files.in_new_bucket: marks papers whose finished PDF also lives in the second (new) Backblaze bucket

Revision ID: 0009
Revises: 0008
"""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Additive and instant (a constant default): nothing is rewritten, and the old code ignores the column.
    op.execute("alter table files add column if not exists in_new_bucket boolean not null default false")


def downgrade() -> None:
    op.execute("alter table files drop column if exists in_new_bucket")
