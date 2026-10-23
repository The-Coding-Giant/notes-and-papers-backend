"""stored files without the cover pages: they are added when the file is served

Revision ID: 0006
Revises: 0005
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing files already have their covers inside, so they default to false.
    op.execute("alter table files add column needs_covers boolean not null default false")


def downgrade() -> None:
    op.execute("alter table files drop column needs_covers")
