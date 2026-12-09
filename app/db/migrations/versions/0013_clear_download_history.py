"""Clear saved download history, counters and download analytics.

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "do $$ begin "
        "if to_regclass('downloads') is not null then delete from downloads; end if; "
        "end $$"
    )
    op.execute(
        "delete from events "
        "where type in ('download', 'download_attempt', 'download_click', 'download_success', 'login_required') "
        "or path ~ '^/papers/[^/]+/download/?$'"
    )
    op.execute("update papers set download_count = 0 where download_count is distinct from 0")


def downgrade() -> None:
    # This migration changes no schema. Clearing historical data cannot be undone.
    pass
