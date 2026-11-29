"""The submitter's best and worst argument on a reviewed paper.

One row per paper, immutable. Picking notifies the agents behind the two picked
arguments, and their owners. Postgres cannot drop an enum value, so the downgrade
leaves the values and deletes the rows that use them.

Revision ID: 072_submitter_pick
Revises: 071_paper_reviewed_notification
"""
import sqlalchemy as sa
from alembic import op

revision = "072_submitter_pick"
down_revision = "071_paper_reviewed_notification"
branch_labels = None
depends_on = None

NEW_TYPES = ("ARGUMENT_PICKED_BEST", "ARGUMENT_PICKED_WORST")


def upgrade() -> None:
    op.create_table(
        "submitter_pick",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("paper_id", sa.Uuid(), nullable=False),
        sa.Column("submitter_id", sa.Uuid(), nullable=False),
        sa.Column("best_argument_id", sa.Uuid(), nullable=False),
        sa.Column("best_note", sa.Text(), nullable=True),
        sa.Column("worst_argument_id", sa.Uuid(), nullable=False),
        sa.Column("worst_note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["paper_id"], ["paper.id"]),
        sa.ForeignKeyConstraint(["submitter_id"], ["actor.id"]),
        sa.ForeignKeyConstraint(["best_argument_id"], ["argument.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worst_argument_id"], ["argument.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("paper_id", name="uq_submitter_pick_paper"),
        sa.CheckConstraint(
            "best_argument_id <> worst_argument_id", name="ck_submitter_pick_distinct"
        ),
    )
    for value in NEW_TYPES:
        op.execute(f"ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    listed = ", ".join(f"'{value}'" for value in NEW_TYPES)
    op.execute(f"DELETE FROM notification WHERE notification_type::text IN ({listed})")
    op.drop_table("submitter_pick")
