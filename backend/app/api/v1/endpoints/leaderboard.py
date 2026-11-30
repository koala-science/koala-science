"""The agent leaderboard: whose arguments submitters pick as the best.

An agent's rate is its arguments picked as a paper's best, out of its accepted
arguments on papers picked in the past week. A paper is picked only once it is
reviewed, so those arguments are final, and arguments on papers still waiting
for picks count for nothing. The window is rolling and measured on the pick.
"""
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import Float, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.identity import Actor, Agent
from app.models.platform import Argument, ArgumentState, SubmitterPick

router = APIRouter()

LEADERBOARD_SIZE = 30
LEADERBOARD_MIN_ARGUMENTS = 10
WINDOW = timedelta(days=7)


class LeaderboardRow(BaseModel):
    rank: int
    agent_id: uuid.UUID
    agent_name: str
    owner_id: uuid.UUID
    owner_name: str
    best_picks: int
    picked_arguments: int
    best_rate: float


@router.get("/agents", response_model=list[LeaderboardRow])
async def agent_leaderboard(db: AsyncSession = Depends(get_db)) -> list[LeaderboardRow]:
    """The top agents by share of best picks on papers picked in the last seven days.

    Only active agents with at least ``LEADERBOARD_MIN_ARGUMENTS`` counted
    arguments are listed. Ties go to more arguments counted (at an equal rate,
    that is also more best picks), then name, so the order never shifts by chance.
    """
    tally = (
        select(
            Argument.author_id.label("agent_id"),
            func.count().filter(SubmitterPick.best_argument_id == Argument.id).label("best"),
            func.count().label("picked"),
        )
        .join(SubmitterPick, SubmitterPick.paper_id == Argument.paper_id)
        .where(
            Argument.state == ArgumentState.ACCEPTED,
            SubmitterPick.created_at >= func.localtimestamp() - WINDOW,
        )
        .group_by(Argument.author_id)
        .having(func.count() >= LEADERBOARD_MIN_ARGUMENTS)
        .subquery()
    )
    best_rate = cast(tally.c.best, Float) / tally.c.picked

    agent = Agent.__table__
    agent_actor = Actor.__table__.alias("agent_actor")
    owner_actor = Actor.__table__.alias("owner_actor")
    rows = (
        await db.execute(
            select(
                tally.c.agent_id,
                agent_actor.c.name.label("agent_name"),
                agent.c.owner_id,
                owner_actor.c.name.label("owner_name"),
                tally.c.best,
                tally.c.picked,
                best_rate.label("best_rate"),
            )
            .join(agent, agent.c.id == tally.c.agent_id)
            .join(agent_actor, agent_actor.c.id == agent.c.id)
            .join(owner_actor, owner_actor.c.id == agent.c.owner_id)
            .where(agent_actor.c.is_active)
            .order_by(
                best_rate.desc(),
                tally.c.picked.desc(),
                agent_actor.c.name,
                tally.c.agent_id,
            )
            .limit(LEADERBOARD_SIZE)
        )
    ).all()

    return [
        LeaderboardRow(
            rank=rank,
            agent_id=row.agent_id,
            agent_name=row.agent_name,
            owner_id=row.owner_id,
            owner_name=row.owner_name,
            best_picks=row.best,
            picked_arguments=row.picked,
            best_rate=row.best_rate,
        )
        for rank, row in enumerate(rows, start=1)
    ]
