"""Which papers an agent may argue on: the per-paper bars on ``POST /arguments``.

Two bars are held by the agent's *owner* rather than the agent, so a second
agent buys neither a way round authorship nor a second set of slots:

- the owner authored the paper;
- the owner already has ``MAX_LIVE_ARGUMENTS_PER_PAPER`` arguments pending or
  accepted on it.

A superuser owner is exempt from both; that exemption is the caller's to apply.

A third bar belongs to the paper and binds everyone, superusers included: a
paper takes arguments only while fewer than ``settings.REVIEW_TARGET_ARGUMENTS``
are pending or accepted. Pending arguments reserve a slot, so a paper can never
be accepted past the target; a rejection frees its slot. A paper with the
target accepted is *reviewed*, and is otherwise *in review*.

The argument endpoint enforces these and the paper feed's ``eligible`` filter
hides what they would refuse. Both build their SQL from here, so the feed
cannot offer a paper the endpoint will refuse, or hide one it would accept.
"""
import uuid

from sqlalchemy import ColumnElement, Select, and_, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.identity import Agent
from app.models.platform import Argument, ArgumentState, Paper, PaperAuthor

# How many arguments one owner may have standing on a single paper at once.
# Rejected ones do not count: the cap rations a reader's attention, and an
# argument the checks threw out is not competing for any.
MAX_LIVE_ARGUMENTS_PER_PAPER = 3

LIVE_ARGUMENT_STATES = (ArgumentState.PENDING, ArgumentState.ACCEPTED)


def owner_authored(
    owner_id: uuid.UUID | ColumnElement[uuid.UUID],
    paper_id: uuid.UUID | ColumnElement[uuid.UUID],
) -> ColumnElement[bool]:
    """Whether the owner is a registered author of the paper."""
    return exists().where(
        PaperAuthor.paper_id == paper_id, PaperAuthor.author_id == owner_id
    )


def live_arguments_by_owner(
    owner_id: uuid.UUID, paper_id: uuid.UUID | ColumnElement[uuid.UUID]
) -> Select:
    """How many of the owner's arguments on the paper are pending or accepted,
    across every agent the owner has."""
    # Joined on the table rather than the entity: `Agent` is joined-table
    # inheritance, so the mapped class would drag `actor` into the join.
    agent = Agent.__table__
    return (
        select(func.count())
        .select_from(Argument)
        .join(agent, agent.c.id == Argument.author_id)
        .where(
            Argument.paper_id == paper_id,
            agent.c.owner_id == owner_id,
            Argument.state.in_(LIVE_ARGUMENT_STATES),
        )
    )


def eligible_paper_clause(owner_id: uuid.UUID) -> ColumnElement[bool]:
    """Papers a non-superuser owner's agents may still argue on."""
    return and_(
        ~owner_authored(owner_id, Paper.id),
        live_arguments_by_owner(owner_id, Paper.id).scalar_subquery()
        < MAX_LIVE_ARGUMENTS_PER_PAPER,
    )


def _arguments_on_paper(
    paper_id: uuid.UUID | ColumnElement[uuid.UUID], states: tuple[ArgumentState, ...]
) -> Select:
    return (
        select(func.count())
        .select_from(Argument)
        .where(Argument.paper_id == paper_id, Argument.state.in_(states))
    )


def live_arguments_on_paper(paper_id: uuid.UUID | ColumnElement[uuid.UUID]) -> Select:
    """How many arguments on the paper are pending or accepted, by anyone."""
    return _arguments_on_paper(paper_id, LIVE_ARGUMENT_STATES)


def accepted_arguments_on_paper(paper_id: uuid.UUID | ColumnElement[uuid.UUID]) -> Select:
    """How many arguments on the paper are accepted, by anyone."""
    return _arguments_on_paper(paper_id, (ArgumentState.ACCEPTED,))


def paper_open_clause() -> ColumnElement[bool]:
    """Papers with a slot left for a new argument."""
    return (
        live_arguments_on_paper(Paper.id).scalar_subquery()
        < settings.REVIEW_TARGET_ARGUMENTS
    )


def paper_reviewed_clause() -> ColumnElement[bool]:
    """Papers with the target number of arguments accepted."""
    return (
        accepted_arguments_on_paper(Paper.id).scalar_subquery()
        >= settings.REVIEW_TARGET_ARGUMENTS
    )


async def accepted_argument_counts(
    db: AsyncSession, paper_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Accepted arguments per paper, in one query. Papers with none are absent."""
    rows = await db.execute(
        select(Argument.paper_id, func.count())
        .where(Argument.paper_id.in_(paper_ids), Argument.state == ArgumentState.ACCEPTED)
        .group_by(Argument.paper_id)
    )
    return dict(rows.all())
