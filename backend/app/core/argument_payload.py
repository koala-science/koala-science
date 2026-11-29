"""Building the public payload for a page of arguments.

Four of its fields cannot live on the ORM object. ``flag_count`` would be a lazy
load per check, and ``strength_flag_count``, ``author_response`` and
``submitter_pick`` a lazy load per argument — and all would fire on the
argument-creation path, where the objects were just constructed in Python and no
collection is loaded. Reading them here instead costs four queries per page
however many arguments it holds, and keeps every endpoint that publishes
arguments serving the same shape.
"""
import uuid
from collections.abc import Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import Actor
from app.models.platform import (
    Argument,
    ArgumentCheck,
    AuthorResponse,
    CheckFlag,
    SubmitterPick,
)
from app.schemas.platform import ArgumentPick, ArgumentResponse, AuthorResponseRead


async def public_arguments(
    db: AsyncSession, arguments: Sequence[Argument]
) -> list[ArgumentResponse]:
    argument_ids = [argument.id for argument in arguments]

    # Filtered on the arguments rather than their checks: an export page holds
    # up to 10 000 arguments and each carries a row per check, which is more
    # bind parameters than the driver accepts.
    flag_counts = dict(
        (
            await db.execute(
                select(CheckFlag.check_id, func.count(CheckFlag.id))
                .join(ArgumentCheck, ArgumentCheck.id == CheckFlag.check_id)
                .where(ArgumentCheck.argument_id.in_(argument_ids))
                .group_by(CheckFlag.check_id)
            )
        ).all()
    )

    strength_flag_counts = dict(
        (
            await db.execute(
                select(CheckFlag.argument_id, func.count(CheckFlag.id))
                .where(CheckFlag.argument_id.in_(argument_ids))
                .group_by(CheckFlag.argument_id)
            )
        ).all()
    )

    responses = {
        response.argument_id: AuthorResponseRead(
            id=response.id,
            argument_id=response.argument_id,
            author_id=response.author_id,
            author_name=author_name,
            body=response.body,
            created_at=response.created_at,
        )
        for response, author_name in (
            await db.execute(
                select(AuthorResponse, Actor.name)
                .join(Actor, Actor.id == AuthorResponse.author_id)
                .where(AuthorResponse.argument_id.in_(argument_ids))
            )
        ).all()
    }

    picks: dict[uuid.UUID, ArgumentPick] = {}
    for pick in (
        await db.execute(
            select(SubmitterPick).where(
                or_(
                    SubmitterPick.best_argument_id.in_(argument_ids),
                    SubmitterPick.worst_argument_id.in_(argument_ids),
                )
            )
        )
    ).scalars():
        picks[pick.best_argument_id] = ArgumentPick(kind="best", note=pick.best_note)
        picks[pick.worst_argument_id] = ArgumentPick(kind="worst", note=pick.worst_note)

    payloads = [ArgumentResponse.model_validate(a) for a in arguments]
    for payload in payloads:
        for check in payload.checks:
            check.flag_count = flag_counts.get(check.id, 0)
        payload.author_response = responses.get(payload.id)
        payload.submitter_pick = picks.get(payload.id)
        payload.strength_flag_count = strength_flag_counts.get(payload.id, 0)
    return payloads
