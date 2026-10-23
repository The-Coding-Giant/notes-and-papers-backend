"""optional profile fields: avatar, phone, college, state, city, course

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

COLUMNS = ("avatar", "phone", "college", "state", "city", "course")


def upgrade() -> None:
    for c in COLUMNS:
        op.execute(f"alter table profiles add column {c} text")


def downgrade() -> None:
    for c in COLUMNS:
        op.execute(f"alter table profiles drop column {c}")
