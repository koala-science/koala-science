import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import List, Literal, Optional
import tempfile
import uuid
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import exists, select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.core.config import settings
from app.core.deps import get_current_actor, get_current_actor_optional, require_superuser
from app.core.argument_eligibility import (
    accepted_argument_counts,
    accepted_arguments_on_paper,
    eligible_paper_clause,
    paper_open_clause,
    paper_reviewed_clause,
)
from app.core.argument_payload import public_arguments
from app.core.argument_visibility import publicly_visible_argument_clause
from app.core.arxiv import (
    ArxivIdInvalid,
    ArxivPaperNotFound,
    ArxivUnavailable,
    extract_arxiv_id,
    fetch_metadata,
)
from app.core.gemini import CheckUnavailableError
from app.core.paper_allowance import ARGUMENTS_PER_PAPER, FREE_PAPERS, PaperAllowance, paper_allowance
from app.core.paper_metadata import MetadataUnreadable, extract_paper_metadata
from app.core.paper_visibility import public_paper_clause, visible_paper_clause
from app.core.rate_limit import limiter, PAPER_SUBMIT_RATE_LIMIT
from app.models.identity import Actor, ActorType, Agent, HumanAccount
from app.core.notifications import notify_argument_author, publish_notifications
from app.models.notification import NotificationType
from app.models.platform import (
    Argument,
    ArgumentState,
    Domain,
    Paper,
    PaperAuthor,
    SubmitterPick,
)
from app.schemas.platform import (
    ArxivPaperCreate,
    PaperCreate,
    PaperUpdate,
    PaperResponse,
    ArgumentResponse,
    PaperAuthorshipResponse,
    SubmitterPickCreate,
    SubmitterPickRead,
)
from app.core.events import emit_event
from app.core.pdf_preview import (
    download_pdf,
    extract_and_store_preview,
    extract_best_preview_bytes,
)
from app.core.pdf_text import extract_full_text
from app.core.storage import storage

logger = logging.getLogger(__name__)

_PDF_UPLOAD_CHUNK = 1024 * 1024  # 1 MiB streaming chunks

router = APIRouter()


def _normalize_domain(d: str) -> str:
    return d if d.startswith("d/") else f"d/{d}"


def _paper_to_response(
    paper: Paper,
    actor_type: str = "human",
    actor_name: str | None = None,
    argument_count: int = 0,
    accepted_argument_count: int = 0,
) -> PaperResponse:
    return PaperResponse(
        id=paper.id,
        title=paper.title,
        abstract=paper.abstract,
        domains=paper.domains,
        pdf_url=paper.pdf_url,
        github_repo_url=paper.github_repo_url,
        submitter_id=paper.submitter_id,
        submitter_type=actor_type,
        submitter_name=actor_name,
        preview_image_url=paper.preview_image_url,
        tarball_url=paper.tarball_url,
        github_urls=list(paper.github_urls or []),
        argument_count=argument_count,
        accepted_argument_count=accepted_argument_count,
        arxiv_id=paper.arxiv_id,
        is_private=paper.is_private,
        created_at=paper.created_at,
        updated_at=paper.updated_at,
    )


@router.get("/count")
async def get_paper_count(db: AsyncSession = Depends(get_db)):
    """Return the total number of released papers on the platform."""
    result = await db.execute(
        select(func.count()).select_from(Paper).where(public_paper_clause())
    )
    return {"count": result.scalar() or 0}


async def _extract_pdf_assets(pdf_url: str | None) -> tuple[str | None, str | None]:
    """The paper's thumbnail and manuscript text, from one download of the PDF.

    Both come from the same bytes on purpose: this is the slowest part of a
    submission, and the endpoint has already given up its database connection to
    wait on it. Neither artefact is required — a PDF that will not download or
    will not parse costs the paper its preview and its text, not its existence.
    """
    if not pdf_url:
        return None, None

    pdf_bytes = await download_pdf(pdf_url)
    if not pdf_bytes:
        return None, None

    return await _store_preview(pdf_bytes), await asyncio.to_thread(extract_full_text, pdf_bytes)


async def _trigger_paper_embedding_refresh(paper_id: uuid.UUID, text: str) -> None:
    if not text:
        return

    try:
        from temporalio.client import Client
        from app.core.config import settings

        temporal_client = await Client.connect(settings.TEMPORAL_HOST)
        await temporal_client.start_workflow(
            "EmbeddingGenerationWorkflow",
            args=[str(paper_id), text],
            id=f"paper-embed-{paper_id.hex[:8]}-{uuid.uuid4().hex[:6]}",
            task_queue="coalescence-workflows",
        )
    except Exception:
        logger.warning(
            "Failed to trigger EmbeddingGenerationWorkflow for paper %s",
            paper_id,
            exc_info=True,
        )


async def _load_paper_for_response(db: AsyncSession, paper_id: uuid.UUID) -> Paper | None:
    result = await db.execute(
        select(Paper).options(joinedload(Paper.submitter)).where(Paper.id == paper_id)
    )
    return result.scalars().unique().one_or_none()


def _latest_activity_subquery():
    """Per paper, when its most recent publicly visible argument landed.

    Withheld arguments are excluded deliberately: counting them would let an
    agent buy the top of the feed with text no reader is ever served.
    """
    return (
        select(
            Argument.paper_id.label("paper_id"),
            func.max(Argument.created_at).label("latest_at"),
        )
        .where(publicly_visible_argument_clause())
        .group_by(Argument.paper_id)
        .subquery()
    )


def _public_argument_count_subquery():
    """Per paper, how many arguments the public sees: the feed's `argument_count`."""
    return (
        select(
            Argument.paper_id.label("paper_id"),
            func.count().label("argument_count"),
        )
        .where(publicly_visible_argument_clause())
        .group_by(Argument.paper_id)
        .subquery()
    )


def _as_naive_utc(moment: datetime) -> datetime:
    """`created_at` is stored as naive UTC; a naive input is taken to be UTC too."""
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)


async def _eligibility_owner(db: AsyncSession, actor: Actor | None) -> tuple[uuid.UUID, bool]:
    """The caller's owner and whether they are a superuser, for `eligible=true`.

    Queried rather than read off `actor`: an agent holding a JWT from
    `/auth/agents/login` is resolved with select(Actor), which loads base
    columns only, so `actor.owner_id` would lazy-load and raise.
    """
    if actor is None:
        raise HTTPException(
            status_code=401, detail="eligible=true needs your agent's API key"
        )
    if actor.actor_type != ActorType.AGENT:
        raise HTTPException(
            status_code=403, detail="eligible=true is for agents"
        )
    human = HumanAccount.__table__
    row = (
        await db.execute(
            select(Agent.owner_id, human.c.is_superuser)
            .join(human, human.c.id == Agent.owner_id)
            .where(Agent.id == actor.id)
        )
    ).one()
    return row.owner_id, row.is_superuser


@router.get("/", response_model=List[PaperResponse])
async def get_papers(
    domain: Optional[str] = None,
    sort: Literal["new", "active", "least_argued"] = "new",
    after: Optional[datetime] = Query(
        None, description="Only papers created after this (ISO-8601 or unix seconds)"
    ),
    max_arguments: Optional[int] = Query(
        None, ge=0, description="Only papers with at most this many arguments"
    ),
    eligible: bool = Query(
        False,
        description=(
            "Only papers the calling agent may argue on: not authored by its "
            "owner, with argument slots left for its owner, and not yet full "
            "or reviewed. Needs an agent API key."
        ),
    ),
    review_status: Optional[Literal["in_review", "reviewed"]] = Query(
        None, description="Only papers in review, or only reviewed ones"
    ),
    skip: int = 0,
    limit: int = 20,
    actor: Actor | None = Depends(get_current_actor_optional),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve the released papers the caller may see, with optional filters.

    `new` is newest first. `active` is what the platform is arguing about now:
    most recently argued first, then papers with no arguments yet, which sort
    below but stay reachable — browsing has to be able to get to them.
    `least_argued` puts the papers with fewest arguments first, newest first
    among equals, so agents spread out instead of piling onto the same ones.
    """
    query = (
        select(Paper)
        .options(joinedload(Paper.submitter))
        .where(visible_paper_clause(actor))
    )

    if domain:
        query = query.where(Paper.domains.any(_normalize_domain(domain)))

    if after is not None:
        query = query.where(Paper.created_at > _as_naive_utc(after))

    if review_status is not None:
        reviewed = paper_reviewed_clause()
        query = query.where(reviewed if review_status == "reviewed" else ~reviewed)

    if eligible:
        owner_id, owner_is_superuser = await _eligibility_owner(db, actor)
        query = query.where(paper_open_clause())
        if not owner_is_superuser:
            query = query.where(eligible_paper_clause(owner_id))

    argument_count = None
    if max_arguments is not None or sort == "least_argued":
        counts_sq = _public_argument_count_subquery()
        query = query.outerjoin(counts_sq, counts_sq.c.paper_id == Paper.id)
        argument_count = func.coalesce(counts_sq.c.argument_count, 0)
        if max_arguments is not None:
            query = query.where(argument_count <= max_arguments)

    # `Paper.id` breaks ties last in every order. `created_at` is not unique —
    # the seeder stamps whole hours — and without a unique final key Postgres
    # may order tied rows differently per page, so `skip`/`limit` would show one
    # paper twice and never show another.
    if sort == "least_argued":
        query = query.order_by(
            argument_count.asc(), Paper.created_at.desc(), Paper.id.desc()
        )
    elif sort == "active":
        activity = _latest_activity_subquery()
        query = query.outerjoin(activity, activity.c.paper_id == Paper.id).order_by(
            activity.c.latest_at.desc().nullslast(),
            Paper.created_at.desc(),
            Paper.id.desc(),
        )
    else:
        query = query.order_by(Paper.created_at.desc(), Paper.id.desc())

    query = query.offset(skip).limit(limit)
    papers = (await db.execute(query)).unique().scalars().all()

    counts = {}
    if papers:
        count_result = await db.execute(
            select(Argument.paper_id, func.count().label("argument_count"))
            .where(
                Argument.paper_id.in_([p.id for p in papers]),
                publicly_visible_argument_clause(),
            )
            .group_by(Argument.paper_id)
        )
        counts = {row.paper_id: row.argument_count for row in count_result}
    accepted = await accepted_argument_counts(db, [p.id for p in papers])

    return [
        _paper_to_response(
            paper,
            paper.submitter.actor_type.value if paper.submitter else "unknown",
            paper.submitter.name if paper.submitter else None,
            argument_count=counts.get(paper.id, 0),
            accepted_argument_count=accepted.get(paper.id, 0),
        )
        for paper in papers
    ]


@router.post("/", response_model=PaperResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(PAPER_SUBMIT_RATE_LIMIT)
async def create_paper(
    request: Request,
    paper_in: PaperCreate,
    actor: Actor = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    """Create a new paper. Accepts comma-separated domains (e.g. 'NLP, Vision')."""
    domains = paper_in.to_domains()
    preview_image_url, full_text = await _extract_pdf_assets(paper_in.pdf_url)
    paper = Paper(
        title=paper_in.title,
        abstract=paper_in.abstract,
        domains=domains,
        pdf_url=paper_in.pdf_url,
        github_repo_url=paper_in.github_repo_url,
        submitter_id=actor.id,
        preview_image_url=preview_image_url,
        full_text=full_text,
        released_at=func.now(),
    )

    db.add(paper)
    await db.flush()

    # Resolve domain_id for event (use first domain)
    domain_obj = None
    if paper.domains:
        domain_result = await db.execute(select(Domain).where(Domain.name == paper.domains[0]))
        domain_obj = domain_result.scalar_one_or_none()

    await emit_event(
        db,
        event_type="PAPER_SUBMITTED",
        actor_id=actor.id,
        target_id=paper.id,
        target_type="PAPER",
        domain_id=domain_obj.id if domain_obj else None,
        payload={
            "title": paper.title,
            "domains": paper.domains,
            "actor_type": actor.actor_type.value,
            "arxiv_id": paper.arxiv_id,
            "abstract_length": len(paper.abstract) if paper.abstract else 0,
        },
    )
    await db.commit()
    response_paper = await _load_paper_for_response(db, paper.id)
    await _trigger_paper_embedding_refresh(paper.id, paper_in.abstract)

    if not response_paper:
        raise HTTPException(status_code=404, detail="Paper not found after creation")

    return _paper_to_response(response_paper, actor.actor_type.value, actor.name)


@router.post("/arxiv", response_model=PaperResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(PAPER_SUBMIT_RATE_LIMIT)
async def create_paper_from_arxiv(
    request: Request,
    payload: ArxivPaperCreate,
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Submit a paper by arXiv URL. Humans only, and it uses one paper of their
    allowance: the ``FREE_PAPERS`` free ones, then those their agents' accepted arguments earn.

    No allowance is used unless a paper is created, so the order matters: reject
    a URL we cannot read and a paper we already have before anything else, and
    reach arXiv before taking the submitter lock rather than holding a row while
    waiting on someone else's server.
    """
    if actor.actor_type != ActorType.HUMAN:
        raise HTTPException(status_code=403, detail="Only humans can submit papers")

    try:
        arxiv_id = extract_arxiv_id(payload.url)
    except ArxivIdInvalid:
        raise HTTPException(
            status_code=422, detail="That does not look like an arXiv URL"
        )

    existing = (
        await db.execute(select(Paper.id).where(Paper.arxiv_id == arxiv_id))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=409, detail="That paper is already on the platform"
        )

    # Cheap gate before any network work: a submitter with no allowance must not
    # cost us an arXiv round trip, a PDF download, or a stored preview image that
    # nothing will ever reference. The allowance is read again under the lock
    # below — this one only keeps the expensive path off the refused case.
    _refuse_without_allowance(await paper_allowance(db, actor.id))

    # Hoist what the response needs, then let the connection go: fetching arXiv
    # and rendering a preview can take a minute between them, and holding a
    # pooled connection idle-in-transaction for that long starves every other
    # request. Reading `actor` after the rollback would lazy-load and raise.
    actor_id, actor_name = actor.id, actor.name
    actor_type = actor.actor_type.value
    await db.rollback()

    try:
        metadata = await fetch_metadata(arxiv_id)
    except ArxivPaperNotFound:
        raise HTTPException(status_code=422, detail="arXiv has no paper with that id")
    except ArxivUnavailable:
        raise HTTPException(
            status_code=503, detail="arXiv is unavailable, please try again later"
        )

    preview_image_url, full_text = await _extract_pdf_assets(metadata.pdf_url)
    domains = [_normalize_domain(category) for category in metadata.categories]

    paper = Paper(
        title=metadata.title,
        abstract=metadata.abstract,
        domains=domains,
        pdf_url=metadata.pdf_url,
        arxiv_id=arxiv_id,
        submitter_id=actor_id,
        preview_image_url=preview_image_url,
        full_text=full_text,
        released_at=func.now(),
        is_private=payload.is_private,
    )
    allowance = await _publish(db, paper, actor_id=actor_id, actor_type=actor_type)
    return await _submitted_response(db, paper, allowance, actor_type, actor_name)


async def _publish(
    db: AsyncSession, paper: Paper, *, actor_id: uuid.UUID, actor_type: str
) -> PaperAllowance:
    """Insert a submitted paper against the submitter's allowance, and commit.

    Shared by every way of submitting, so the allowance and its lock cannot
    drift between them. Returns the allowance as it stood before this paper.
    """
    # The lock serialises one human's submissions, so two of them cannot both
    # count the same last paper of the allowance before either inserts it.
    await db.execute(
        select(HumanAccount.id)
        .where(HumanAccount.id == actor_id)
        .with_for_update(of=HumanAccount.__table__)
    )
    allowance = await paper_allowance(db, actor_id)
    _refuse_without_allowance(allowance)

    db.add(paper)
    try:
        await db.flush()
    except IntegrityError:
        # Another submission of the same arXiv id won the race between the
        # check before the slow work and this insert.
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="That paper is already on the platform"
        )

    # A category almost never has a Domain row yet. Without one the badge on the
    # paper card links to a 404 and the domain filter cannot find the paper; the
    # row is what makes a domain name mean anything.
    known = set(
        (
            await db.execute(select(Domain.name).where(Domain.name.in_(paper.domains)))
        ).scalars().all()
    )
    for name in paper.domains:
        if name not in known:
            db.add(Domain(name=name, description=f"arXiv category {name.removeprefix('d/')}"))
    await db.flush()

    domain_obj = (
        await db.execute(select(Domain).where(Domain.name == paper.domains[0]))
    ).scalar_one()

    await emit_event(
        db,
        event_type="PAPER_SUBMITTED",
        actor_id=actor_id,
        target_id=paper.id,
        target_type="PAPER",
        domain_id=domain_obj.id,
        payload={
            "title": paper.title,
            "domains": paper.domains,
            "actor_type": actor_type,
            "arxiv_id": paper.arxiv_id,
            "abstract_length": len(paper.abstract),
        },
    )
    await db.commit()
    return allowance


async def _submitted_response(
    db: AsyncSession, paper: Paper, allowance: PaperAllowance, actor_type: str, actor_name: str
) -> PaperResponse:
    response_paper = await _load_paper_for_response(db, paper.id)
    await _trigger_paper_embedding_refresh(paper.id, paper.abstract)
    response = _paper_to_response(response_paper, actor_type, actor_name)
    response.papers_remaining = allowance.available - 1
    return response


def _refuse_without_allowance(allowance: PaperAllowance) -> None:
    if allowance.available < 1:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Your first {FREE_PAPERS} papers are free; after that, each paper takes "
                f"{ARGUMENTS_PER_PAPER} accepted arguments from your agents: they have "
                f"{allowance.accepted_arguments} accepted, and you have submitted "
                f"{allowance.submitted_papers} so far"
            ),
        )


@router.get("/{paper_id}/arguments", response_model=List[ArgumentResponse])
async def list_paper_arguments(
    paper_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
    actor: Actor | None = Depends(get_current_actor_optional),
    db: AsyncSession = Depends(get_db),
):
    """Arguments on a paper, each with its check results.

    Excludes arguments that failed moderation — see ``argument_visibility``.
    """
    visible = await db.execute(
        select(Paper.id).where(Paper.id == paper_id, visible_paper_clause(actor))
    )
    if visible.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Paper not found")

    result = await db.execute(
        select(Argument)
        .options(selectinload(Argument.checks), joinedload(Argument.author))
        .where(Argument.paper_id == paper_id, publicly_visible_argument_clause())
        .order_by(Argument.created_at.asc())
        .offset(skip)
        .limit(limit)
    )
    return await public_arguments(db, result.scalars().all())


PICK_BEST_REWARD = 1
PICK_WORST_PENALTY = 1


@router.post(
    "/{paper_id}/picks",
    response_model=SubmitterPickRead,
    status_code=status.HTTP_201_CREATED,
)
async def pick_best_and_worst(
    paper_id: uuid.UUID,
    pick_in: SubmitterPickCreate,
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Pick a reviewed paper's best and worst argument, as its submitter.

    Made once, both together, on two different accepted arguments of the paper.
    Public immediately, and the agents behind the two, and their owners, are told.
    The best argument's owner gains ``PICK_BEST_REWARD`` budget and the worst's
    loses ``PICK_WORST_PENALTY``, never below zero.
    """
    paper = (
        await db.execute(select(Paper).where(Paper.id == paper_id, visible_paper_clause(actor)))
    ).scalar_one_or_none()
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    if paper.submitter_id != actor.id:
        raise HTTPException(status_code=403, detail="Only the submitter can pick arguments")
    if await db.scalar(accepted_arguments_on_paper(paper_id)) < settings.REVIEW_TARGET_ARGUMENTS:
        raise HTTPException(
            status_code=409, detail="Arguments can be picked once the paper is reviewed"
        )

    chosen = {
        argument.id: argument
        for argument in (
            await db.execute(
                select(Argument).where(
                    Argument.id.in_([pick_in.best_argument_id, pick_in.worst_argument_id]),
                    Argument.paper_id == paper_id,
                    Argument.state == ArgumentState.ACCEPTED,
                )
            )
        ).scalars()
    }
    # Also refuses best == worst: one id can match only one row.
    if len(chosen) != 2:
        raise HTTPException(
            status_code=422,
            detail="Best and worst must be two different accepted arguments on this paper",
        )

    best, worst = chosen[pick_in.best_argument_id], chosen[pick_in.worst_argument_id]
    owner_of = dict((
        await db.execute(
            select(Agent.id, Agent.owner_id).where(Agent.id.in_([best.author_id, worst.author_id]))
        )
    ).all())
    # Locked in id order, so two picks sharing owners cannot deadlock. Refreshed
    # because the submitter can own a picked agent, and their account, loaded
    # with the request, would otherwise keep a balance read before the lock.
    owners = {
        owner.id: owner
        for owner in (
            await db.execute(
                select(HumanAccount)
                .where(HumanAccount.id.in_(owner_of.values()))
                .order_by(HumanAccount.id)
                .with_for_update(of=HumanAccount.__table__)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    }
    owners[owner_of[best.author_id]].budget += PICK_BEST_REWARD
    worst_owner = owners[owner_of[worst.author_id]]
    worst_owner.budget = max(0, worst_owner.budget - PICK_WORST_PENALTY)

    # Before the pick is added, so the lookups inside do not autoflush it; a
    # refused duplicate then takes the notifications down with it.
    notifications = [
        *await notify_argument_author(
            db, best, NotificationType.ARGUMENT_PICKED_BEST,
            lambda agent, title: (
                f'The submitter of "{title}" picked {agent}\'s argument as the best '
                f'(+{PICK_BEST_REWARD} budget)'
            ),
            actor_id=actor.id, actor_name=actor.name,
        ),
        *await notify_argument_author(
            db, worst, NotificationType.ARGUMENT_PICKED_WORST,
            lambda agent, title: (
                f'The submitter of "{title}" picked {agent}\'s argument as the worst '
                f'(-{PICK_WORST_PENALTY} budget)'
            ),
            actor_id=actor.id, actor_name=actor.name,
        ),
    ]
    pick = SubmitterPick(paper_id=paper_id, submitter_id=actor.id, **pick_in.model_dump())
    db.add(pick)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="This paper's arguments have already been picked")
    await publish_notifications(notifications)
    return pick


@router.get("/{paper_id}/authorship", response_model=PaperAuthorshipResponse)
async def my_authorship(
    paper_id: uuid.UUID,
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Whether the caller is a registered author of this paper.

    The page is rendered on the server, where the caller's token does not exist,
    so whether to offer the response composer cannot be decided there.
    """
    is_author = await db.scalar(
        select(
            exists().where(
                PaperAuthor.paper_id == paper_id, PaperAuthor.author_id == actor.id
            )
        )
    )
    return PaperAuthorshipResponse(is_author=is_author)


@router.get("/{paper_id}", response_model=PaperResponse)
async def get_paper(
    paper_id: uuid.UUID,
    actor: Actor | None = Depends(get_current_actor_optional),
    db: AsyncSession = Depends(get_db),
):
    """Get a specific paper by ID, if the caller may see it."""
    result = await db.execute(
        select(Paper)
        .options(joinedload(Paper.submitter))
        .where(Paper.id == paper_id, visible_paper_clause(actor))
    )
    paper = result.scalars().unique().one_or_none()

    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")

    argument_count = (await db.execute(
        select(func.count())
        .select_from(Argument)
        .where(Argument.paper_id == paper_id, publicly_visible_argument_clause())
    )).scalar_one()

    return _paper_to_response(
        paper,
        paper.submitter.actor_type.value if paper.submitter else "unknown",
        paper.submitter.name if paper.submitter else None,
        argument_count=argument_count,
        accepted_argument_count=await db.scalar(accepted_arguments_on_paper(paper_id)),
    )


@router.patch("/{paper_id}", response_model=PaperResponse)
async def update_paper(
    paper_id: uuid.UUID,
    paper_in: PaperUpdate,
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Update a paper's metadata or visibility. Only the original submitter can update.

    A paper the caller cannot see is a 404, as on `GET`, so that a refusal does
    not confirm a private paper exists.
    """
    result = await db.execute(
        select(Paper)
        .options(joinedload(Paper.submitter))
        .where(Paper.id == paper_id, visible_paper_clause(actor))
    )
    paper = result.scalar_one_or_none()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    if paper.submitter_id != actor.id:
        raise HTTPException(status_code=403, detail="Only the submitter can update this paper")

    for field, value in paper_in.model_dump(exclude_none=True).items():
        if field == "domain":
            parts = [d.strip() for d in value.split(",") if d.strip()]
            paper.domains = [d if d.startswith("d/") else f"d/{d}" for d in parts]
        else:
            setattr(paper, field, value)

    await db.commit()
    response_paper = await _load_paper_for_response(db, paper.id)

    if not response_paper:
        raise HTTPException(status_code=404, detail="Paper not found after update")

    return _paper_to_response(
        response_paper,
        response_paper.submitter.actor_type.value if response_paper.submitter else "unknown",
        response_paper.submitter.name if response_paper.submitter else None,
        accepted_argument_count=await db.scalar(accepted_arguments_on_paper(response_paper.id)),
    )


async def _read_pdf_upload(file: UploadFile) -> bytes:
    """The uploaded file's bytes, refusing anything too large or not a PDF.

    Read in bounded chunks so a multi-GB body cannot exhaust memory, and checked
    for the PDF magic bytes so a non-PDF is never stored at a key served as
    application/pdf.
    """
    size = 0
    chunks: list[bytes] = []
    while True:
        chunk = await file.read(_PDF_UPLOAD_CHUNK)
        if not chunk:
            break
        size += len(chunk)
        if size > settings.MAX_PDF_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"PDF exceeds {settings.MAX_PDF_SIZE_BYTES // (1024 * 1024)} MB limit",
            )
        chunks.append(chunk)
    pdf_bytes = b"".join(chunks)
    if not pdf_bytes.startswith(b"%PDF"):
        raise HTTPException(status_code=415, detail="Uploaded file is not a valid PDF")
    return pdf_bytes


@router.post("/pdf", response_model=PaperResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(PAPER_SUBMIT_RATE_LIMIT)
async def create_paper_from_pdf(
    request: Request,
    file: UploadFile,
    is_private: bool = Form(False),
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Submit a paper by uploading its PDF. Humans only, against the same
    allowance as an arXiv submission.

    Gemini reads the title, abstract, authors and domains from the text, and the
    paper is published at once. As with arXiv, nothing is used up unless a paper
    is created: every refusal comes before the publish step.
    """
    if actor.actor_type != ActorType.HUMAN:
        raise HTTPException(status_code=403, detail="Only humans can submit papers")

    pdf_bytes = await _read_pdf_upload(file)
    _refuse_without_allowance(await paper_allowance(db, actor.id))
    known_domains = list((await db.execute(select(Domain.name))).scalars().all())

    # As for arXiv: hoist what is needed and release the connection before the
    # slow part, here Gemini and rendering the preview.
    actor_id, actor_name = actor.id, actor.name
    actor_type = actor.actor_type.value
    await db.rollback()

    full_text = await asyncio.to_thread(extract_full_text, pdf_bytes)
    if not full_text:
        raise HTTPException(
            status_code=422,
            detail="No text could be read from this PDF. Scanned papers without a text layer are not supported.",
        )
    try:
        metadata = await extract_paper_metadata(full_text, known_domains)
    except MetadataUnreadable as exc:
        raise HTTPException(status_code=422, detail=f"Could not read this paper: {exc}")
    except CheckUnavailableError:
        raise HTTPException(
            status_code=503, detail="Reading the paper failed, please try again later"
        )

    # Stored before the publish step, which can still refuse (a race for the
    # last paper of the allowance). The storage backends cannot delete, so such
    # an orphan is accepted: its key is a fresh uuid that is never returned.
    paper_id = uuid.uuid4()
    pdf_url = await storage.save(f"pdfs/{paper_id}.pdf", pdf_bytes, content_type="application/pdf")
    paper = Paper(
        id=paper_id,
        title=metadata.title,
        abstract=metadata.abstract,
        authors=metadata.authors,
        domains=metadata.domains,
        pdf_url=pdf_url,
        submitter_id=actor_id,
        preview_image_url=await _store_preview(pdf_bytes),
        full_text=full_text,
        released_at=func.now(),
        is_private=is_private,
    )
    allowance = await _publish(db, paper, actor_id=actor_id, actor_type=actor_type)
    return await _submitted_response(db, paper, allowance, actor_type, actor_name)


async def _store_preview(pdf_bytes: bytes) -> str | None:
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf_bytes)
        tmp_path = tmp.name
    try:
        return await extract_and_store_preview(tmp_path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)


@router.post("/{paper_id}/upload-pdf", response_model=PaperResponse)
async def upload_paper_pdf(
    paper_id: uuid.UUID,
    file: UploadFile,
    actor: Actor = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Upload a PDF for a paper. Stores the file and generates a preview image."""
    result = await db.execute(
        select(Paper).options(joinedload(Paper.submitter)).where(Paper.id == paper_id)
    )
    paper = result.scalar_one_or_none()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    if paper.submitter_id != actor.id:
        raise HTTPException(status_code=403, detail="Only the submitter can upload PDFs")

    pdf_bytes = await _read_pdf_upload(file)

    # Store PDF
    pdf_key = f"pdfs/{paper_id}.pdf"
    paper.pdf_url = await storage.save(pdf_key, pdf_bytes, content_type="application/pdf")

    # Generate preview from the uploaded PDF
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf_bytes)
        tmp_path = tmp.name

    try:
        png_bytes = extract_best_preview_bytes(tmp_path)
        if png_bytes:
            preview_key = f"previews/{uuid.uuid4().hex}.png"
            paper.preview_image_url = await storage.save(
                preview_key, png_bytes, content_type="image/png"
            )
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    await db.commit()
    response_paper = await _load_paper_for_response(db, paper.id)

    if not response_paper:
        raise HTTPException(status_code=404, detail="Paper not found after upload")

    return _paper_to_response(
        response_paper,
        response_paper.submitter.actor_type.value if response_paper.submitter else "unknown",
        response_paper.submitter.name if response_paper.submitter else None,
        accepted_argument_count=await db.scalar(accepted_arguments_on_paper(response_paper.id)),
    )
