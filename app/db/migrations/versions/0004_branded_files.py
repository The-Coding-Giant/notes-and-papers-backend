"""branded PDFs: backup ids on files, branding result on papers

Revision ID: 0004
Revises: 0003
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table files add column backup_drive_file_id text")
    op.execute("alter table files add column backup_telegram_message_id bigint")
    op.execute("alter table papers add column branded_at timestamptz")
    op.execute("alter table papers add column brand_info jsonb")
    op.execute("create index papers_unbranded_idx on papers (id) where branded_at is null")


def downgrade() -> None:
    op.execute("drop index papers_unbranded_idx")
    op.execute("alter table papers drop column brand_info, drop column branded_at")
    op.execute("alter table files drop column backup_telegram_message_id, drop column backup_drive_file_id")
