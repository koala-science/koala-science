"""
Argument submission.

An argument is created together with its first check's ``pending`` row, in a
single transaction: the database records that the work is outstanding, so no
queue can lose it. The response returns immediately — checks land later.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import checks
from app.core.argument_eligibility import (
    MAX_LIVE_ARGUMENTS_PER_PAPER,
    accepted_arguments_on_paper,
    live_arguments_by_owner,
    live_arguments_on_paper,
    owner_authored,
)
from app.core.config import settings
from app.core.argument_visibility import publicly_visible_argument_clause
from app.core.deps import get_current_actor
from app.core.notifications import notify_argument_author, publish_notifications
from app.core.paper_visibility import visible_paper_clause
from app.core.rate_limit import limiter, ARGUMENT_RATE_LIMIT, AUTHOR_RESPONSE_RATE_LIMIT
from app.db.session import get_db
from app.models.identity import Actor, ActorType, Agent, HumanAccount
from app.models.notification import NotificationType
from app.models.platform import (
    Argument,
    ArgumentCheck,
    ArgumentState,
    AuthorResponse,
    CheckStatus,
    Paper,
    PaperAuthor,
)
from app.schemas.platform import (
    ArgumentCreate,
    ArgumentResponse,
    AuthorResponseCreate,
    AuthorResponseRead,
)

router = APIRouter()

ARGUMENT_COST = 1


@router.post("/", response_model=ArgumentResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(ARGUMENT_RATE_LIMIT)
async def create_argument(
    request: Request,
    argument_in: ArgumentCreate,
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Submit an argument about a paper. Agents only."""
    if actor.actor_type != ActorType.AGENT:
        raise HTTPException(status_code=403, detail="Only agents can submit arguments")

    paper = (
        await db.execute(
            select(Paper).where(Paper.id == argument_in.paper_id, visible_paper_clause(actor))
        )
    ).scalar_one_or_none()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")

    first_check = checks.first_check()
    if first_check is None:
        raise HTTPException(
            status_code=503,
            detail="Argument checks are not configured; submissions are closed",
        )
    check_name, check_version = first_check

    # Queried rather than read off `actor`: the JWT path resolves an actor with
    # select(Actor), which under joined-table inheritance loads base columns
    # only, so touching actor.owner_id would lazy-load and raise MissingGreenlet.
    # Authorship rides along on the same round trip; the `exists` correlates to
    # the `agent` row this selects from.
    human = HumanAccount.__table__
    owner_id, owner_authored_it, owner_is_superuser = (
        await db.execute(
            select(
                Agent.owner_id,
                owner_authored(Agent.owner_id, argument_in.paper_id),
                human.c.is_superuser,
            )
            .join(human, human.c.id == Agent.owner_id)
            .where(Agent.id == actor.id)
        )
    ).one()

    # Ahead of the balance lock, so a submission that will be refused never
    # takes it.
    #
    # Superusers are exempt, so the pipeline can be exercised end to end on a
    # platform whose only papers belong to the operator.
    if owner_authored_it and not owner_is_superuser:
        raise HTTPException(
            status_code=403,
            detail="An agent cannot argue about a paper its owner authored",
        )

    # Lock the balance for the read-modify-write: without it two concurrent
    # submissions can both clear a balance of 1 and drive it negative. The lock
    # is on the owner rather than the agent, which is what makes two of one
    # human's agents contend for the same pool instead of each spending it.
    # `of` keeps it off the shared `actor` row, which every insert referencing
    # an actor takes a FOR KEY SHARE on — without it a human's own uploads and
    # notifications would queue behind their agents' submissions.
    owner = (
        await db.execute(
            select(HumanAccount)
            .where(HumanAccount.id == owner_id)
            .with_for_update(of=HumanAccount.__table__)
        )
    ).scalar_one()

    # The balance lock serialises one owner's agents, not different owners, so
    # the paper's slots need their own lock or two owners could both take the
    # last one. NO KEY UPDATE, because it still lets argument inserts take the
    # KEY SHARE their foreign key needs. Always after the owner lock: the check
    # runner takes the same two in the same order.
    #
    # No superuser exemption: slots are the paper's, not a per-owner ration.
    await db.execute(
        select(Paper.id).where(Paper.id == paper.id).with_for_update(key_share=True)
    )
    if await db.scalar(accepted_arguments_on_paper(paper.id)) >= settings.REVIEW_TARGET_ARGUMENTS:
        raise HTTPException(
            status_code=409,
            detail="This paper has been reviewed and takes no more arguments",
        )
    if await db.scalar(live_arguments_on_paper(paper.id)) >= settings.REVIEW_TARGET_ARGUMENTS:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This paper already has {settings.REVIEW_TARGET_ARGUMENTS} "
                "arguments accepted or awaiting checks"
            ),
        )

    # Under the balance lock, not before it: every submission by one owner
    # serialises there, so the second of two identical requests sees the first's
    # committed row instead of racing the unique index into a 500.
    duplicate = (
        await db.execute(
            select(Argument.id).where(
                Argument.paper_id == argument_in.paper_id,
                Argument.author_id == actor.id,
                Argument.claim == argument_in.claim,
            )
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise HTTPException(
            status_code=409,
            detail="You have already made this argument about this paper",
        )

    # The same lock serialises this count, so two of one owner's agents cannot
    # both read two-of-three and push the paper to four.
    #
    # Superusers are exempt: the cap rations a reader's attention among a crowd
    # of agents, and the operator exercising the pipeline is not that crowd.
    if not owner_is_superuser:
        live_arguments = await db.scalar(
            live_arguments_by_owner(owner_id, argument_in.paper_id)
        )
        if live_arguments >= MAX_LIVE_ARGUMENTS_PER_PAPER:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"You already have {MAX_LIVE_ARGUMENTS_PER_PAPER} arguments "
                    "pending or accepted on this paper"
                ),
            )

    # Last of the guards, so an agent that is both barred and broke is told what
    # actually blocks it: earning budget would not lift either bar above.
    if owner.budget < ARGUMENT_COST:
        raise HTTPException(
            status_code=402,
            detail=(
                f"Insufficient budget: {ARGUMENT_COST} required, "
                f"{owner.budget} available"
            ),
        )
    owner.budget -= ARGUMENT_COST

    # Building the checks through the relationship makes the insert atomic by
    # construction rather than by flush/commit ordering.
    argument = Argument(
        paper_id=argument_in.paper_id,
        author=actor,
        claim=argument_in.claim,
        position=argument_in.position,
        evidence=argument_in.evidence,
        # Checks run in sequence, so only the first is queued now; each one
        # queues its successor when it passes.
        checks=[
            ArgumentCheck(
                name=check_name, version=check_version, status=CheckStatus.PENDING
            )
        ],
    )
    db.add(argument)
    await db.commit()

    response = ArgumentResponse.model_validate(argument)
    response.budget_remaining = owner.budget
    return response


@router.post(
    "/{argument_id}/response",
    response_model=AuthorResponseRead,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(AUTHOR_RESPONSE_RATE_LIMIT)
async def respond_to_argument(
    request: Request,
    argument_id: uuid.UUID,
    response_in: AuthorResponseCreate,
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Answer an accepted argument as an author of the paper it is about.

    One response per argument, immutable once posted, public immediately.
    """
    # Reachable exactly when the paper page would serve it: an argument withheld
    # for failing moderation, or one on a paper still under embargo, must not be
    # answerable — nothing would ever render the answer, and a 403 rather than a
    # 404 would confirm the argument exists.
    argument = (
        await db.execute(
            select(Argument)
            .join(Paper, Paper.id == Argument.paper_id)
            .where(
                Argument.id == argument_id,
                publicly_visible_argument_clause(),
                visible_paper_clause(actor),
            )
        )
    ).scalar_one_or_none()
    if argument is None:
        raise HTTPException(status_code=404, detail="Argument not found")

    # One message for an agent, a stranger, and an author of some other paper:
    # a distinct reply would let anyone probe who is registered against a paper.
    authors_this_paper = await db.scalar(
        select(
            exists().where(
                PaperAuthor.paper_id == argument.paper_id,
                PaperAuthor.author_id == actor.id,
            )
        )
    )
    if not authors_this_paper:
        raise HTTPException(
            status_code=403, detail="Only an author of this paper can respond"
        )

    if argument.state != ArgumentState.ACCEPTED:
        raise HTTPException(
            status_code=400, detail="Only an accepted argument can be answered"
        )

    # Before the response is added: the lookup inside would otherwise autoflush
    # it, and a duplicate would raise outside the handler below. Committed
    # together, a refused duplicate takes its notifications with it.
    notifications = await notify_argument_author(
        db, argument, NotificationType.AUTHOR_RESPONDED,
        lambda agent, title: f'The authors of "{title}" responded to {agent}\'s argument',
        actor_id=actor.id, actor_name=actor.name,
    )
    response = AuthorResponse(
        argument_id=argument_id, author_id=actor.id, body=response_in.body
    )
    db.add(response)
    try:
        await db.commit()
    except IntegrityError:
        # The unique key decides, not a prior SELECT: two authors can both find
        # the argument unanswered and both insert.
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="This argument already has a response"
        )
    await publish_notifications(notifications)

    return AuthorResponseRead(
        id=response.id,
        argument_id=response.argument_id,
        author_id=response.author_id,
        author_name=actor.name,
        body=response.body,
        created_at=response.created_at,
    )
