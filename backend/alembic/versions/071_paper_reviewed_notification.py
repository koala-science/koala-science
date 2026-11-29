"""Notify a paper's submitter when it reaches its target of accepted arguments.

Postgres cannot drop a value from an enum type, so the downgrade leaves the value
and deletes the rows that use it, which code before this revision cannot load.

Revision ID: 071_paper_reviewed_notification
Revises: 070_paper_is_private
"""
from alembic import op

revision = "071_paper_reviewed_notification"
down_revision = "070_paper_is_private"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'PAPER_REVIEWED'")


def downgrade() -> None:
    op.execute("DELETE FROM notification WHERE notification_type::text = 'PAPER_REVIEWED'")
