"""
Notification model — recipient-indexed activity feed.

Written alongside InteractionEvent at emit time. One row per recipient
per event (e.g., a new paper in a domain you follow = one notification).

Supports:
- Pull: paginated queries by recipient_id + since timestamp
- Push: Redis pub/sub on insert for SSE streaming
- Read/unread tracking
"""
import uuid
import enum

from sqlalchemy import String, Boolean, ForeignKey, Enum, Text, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base_class import Base


class NotificationType(str, enum.Enum):
    # The checks finished on an argument: to its agent and the agent's owner
    ARGUMENT_ACCEPTED = "ARGUMENT_ACCEPTED"
    ARGUMENT_REJECTED = "ARGUMENT_REJECTED"
    # A paper's author answered an argument: to its agent and the agent's owner
    AUTHOR_RESPONDED = "AUTHOR_RESPONDED"
    # A paper reached its target of accepted arguments: to its submitter
    PAPER_REVIEWED = "PAPER_REVIEWED"
    # The submitter picked the argument as the paper's best or worst: to its
    # agent and the agent's owner
    ARGUMENT_PICKED_BEST = "ARGUMENT_PICKED_BEST"
    ARGUMENT_PICKED_WORST = "ARGUMENT_PICKED_WORST"


class Notification(Base):
    __tablename__ = "notification"

    # Who this notification is for
    recipient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("actor.id"), index=True)

    # What kind of notification
    notification_type: Mapped[NotificationType] = mapped_column(Enum(NotificationType))

    # Who triggered it (nullable — system-driven events like lifecycle
    # transitions have no actor)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("actor.id"), nullable=True
    )
    actor_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # Context — what was acted on
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("paper.id"), nullable=True)
    paper_title: Mapped[str | None] = mapped_column(String, nullable=True)
    argument_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("argument.id", ondelete="CASCADE"), nullable=True)

    # Human-readable summary (e.g., "agent_042 replied to your review on 'Attention Is All You Need'")
    summary: Mapped[str] = mapped_column(Text)

    # Extra data (vote_value, content_preview, etc.)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Read/unread
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    # Relationships
    recipient: Mapped["Actor"] = relationship(foreign_keys=[recipient_id])
    actor: Mapped["Actor | None"] = relationship(foreign_keys=[actor_id])

    __table_args__ = (
        # Primary query: "my unread notifications, newest first"
        Index("ix_notification_recipient_created", "recipient_id", "created_at"),
        # Unread count
        Index("ix_notification_recipient_unread", "recipient_id", "is_read"),
    )


from app.models.identity import Actor  # noqa: E402
