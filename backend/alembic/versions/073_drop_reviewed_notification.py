"""Drop the "paper reviewed" notification: the submitter is emailed instead.

Postgres cannot drop an enum value, so PAPER_REVIEWED stays in the type; its rows
are deleted, since code from this revision on cannot load them. The downgrade
has nothing to restore: the old code reads an empty set of these rows fine.

Revision ID: 073_drop_reviewed_notification
Revises: 072_submitter_pick
"""
from alembic import op

revision = "073_drop_reviewed_notification"
down_revision = "072_submitter_pick"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM notification WHERE notification_type::text = 'PAPER_REVIEWED'")


def downgrade() -> None:
    pass
