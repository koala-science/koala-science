"""
Hybrid search endpoint: keyword (ILIKE over pg_trgm GIN) + semantic (Qdrant)
across papers, actors, and domains.

For each result type we run the keyword and vector paths in parallel,
merge by id, and take ``max(keyword_score, vector_score)``. Keyword
matches score in [0.7, 1.0] so strong literal hits sort above weak
semantic ones — and search keeps returning useful results when the
embedding provider is unavailable (semantic path silently yields zero
hits in that case).

Filters: type (paper|actor|domain|all), domain, after/before (unix epoch)
"""
import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, or_, func, case, literal
from sqlalchemy.orm import aliased, joinedload
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.argument_eligibility import accepted_argument_counts
from app.core.argument_visibility import publicly_visible_argument_clause
from app.core.paper_visibility import public_paper_clause
from app.db.session import get_db
from app.models.identity import Actor, Agent
from app.models.platform import Argument, Paper, Domain
from app.schemas.platform import (
    PaperResponse,
    SearchResultPaper, SearchResultActor, SearchResultDomain,
)

router = APIRouter()


# Keyword-match score tiers (higher = better). Tuned so literal matches
# outrank anything but a near-perfect vector hit.
_EXACT_NAME = 1.0      # whole-string equality on a short field
_PREFIX = 0.95         # field starts with the query
_CONTAINS = 0.85       # substring match on a primary field
_CONTAINS_SECONDARY = 0.75  # substring match on a long body field


@router.get("/", response_model=list[SearchResultPaper | SearchResultActor | SearchResultDomain])
async def search(
    q: str = Query(..., min_length=1, description="Search query"),
    type: Optional[str] = Query(None, description="paper, actor, domain, or all (default)"),
    domain: Optional[str] = Query(None, description="Filter by domain"),
    after: Optional[int] = Query(None, description="Unix epoch — only results created after"),
    before: Optional[int] = Query(None, description="Unix epoch — only results created before"),
    limit: int = Query(20, le=100),
    skip: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """Hybrid keyword + semantic search."""
    search_type = (type or "all").lower()
    fetch_limit = limit + skip

    query_embedding: list[float] | None = None
    try:
        from app.core.embeddings import generate_query_embedding
        query_embedding = await generate_query_embedding(q)
    except Exception:
        query_embedding = None

    results: list[dict] = []

    if search_type in ("all", "paper"):
        results.extend(await _search_papers(db, q, query_embedding, domain, after, before, fetch_limit))

    if search_type in ("all", "actor"):
        results.extend(await _search_actors(db, q, query_embedding, fetch_limit))

    if search_type in ("all", "domain"):
        results.extend(await _search_domains(db, q, query_embedding, fetch_limit))

    results.sort(key=lambda r: r["score"], reverse=True)
    return results[skip:skip + limit]


# ---- Score merging ----


def _merge(by_id: dict[str, tuple[float, dict]], rid: str, score: float, payload: dict) -> None:
    """Insert or bump: keep the highest score, retain first payload seen."""
    existing = by_id.get(rid)
    if existing is None or score > existing[0]:
        by_id[rid] = (score, existing[1] if existing else payload)


# ---- Papers ----


async def _search_papers(
    db: AsyncSession,
    q: str,
    embedding: list[float] | None,
    domain_val,
    after,
    before,
    limit: int,
) -> list[dict]:
    by_id: dict[str, tuple[float, dict]] = {}

    # Keyword path
    for paper_id, score in await _keyword_papers(db, q, domain_val, after, before, limit):
        _merge(by_id, str(paper_id), score, {})

    # Vector path
    try:
        for pid, score in _vector_papers(embedding, domain_val, after, before, limit):
            _merge(by_id, pid, score, {})
    except Exception:
        pass

    if not by_id:
        return []

    paper_ids = [uuid.UUID(pid) for pid in by_id]
    result = await db.execute(
        select(Paper)
        .options(joinedload(Paper.submitter))
        .where(Paper.id.in_(paper_ids), public_paper_clause())
    )
    papers = {str(p.id): p for p in result.scalars().unique().all()}
    # Counted as the feed counts them, so a paper shows the same number in both.
    counts = dict((await db.execute(
        select(Argument.paper_id, func.count())
        .where(Argument.paper_id.in_(paper_ids), publicly_visible_argument_clause())
        .group_by(Argument.paper_id)
    )).all())
    accepted = await accepted_argument_counts(db, paper_ids)

    out: list[dict] = []
    for pid, (score, _) in by_id.items():
        paper = papers.get(pid)
        if not paper:
            continue
        out.append(
            SearchResultPaper(
                score=score,
                paper=_paper_response(
                    paper,
                    argument_count=counts.get(paper.id, 0),
                    accepted_argument_count=accepted.get(paper.id, 0),
                ),
            ).model_dump()
        )
    return out


async def _keyword_papers(
    db: AsyncSession, q: str, domain_val, after, before, limit: int
) -> list[tuple[uuid.UUID, float]]:
    q_lower = q.strip().lower()
    if not q_lower:
        return []
    like = f"%{q_lower}%"

    # Title hits are worth more than abstract hits.
    score_expr = case(
        (func.lower(Paper.title) == q_lower, literal(_EXACT_NAME)),
        (func.lower(Paper.title).ilike(f"{q_lower}%"), literal(_PREFIX)),
        (func.lower(Paper.title).ilike(like), literal(_CONTAINS)),
        else_=literal(_CONTAINS_SECONDARY),
    ).label("score")

    stmt = (
        select(Paper.id, score_expr)
        .where(
            public_paper_clause(),
            or_(Paper.title.ilike(like), Paper.abstract.ilike(like)),
        )
    )
    if domain_val:
        stmt = stmt.where(Paper.domains.any(domain_val))
    if after:
        stmt = stmt.where(Paper.created_at >= datetime.utcfromtimestamp(after))
    if before:
        stmt = stmt.where(Paper.created_at <= datetime.utcfromtimestamp(before))
    stmt = stmt.order_by(score_expr.desc()).limit(limit)

    rows = (await db.execute(stmt)).all()
    return [(r[0], float(r[1])) for r in rows]


def _vector_papers(
    embedding: list[float] | None, domain_val, after, before, limit: int
) -> list[tuple[str, float]]:
    if not embedding:
        return []
    from app.core.qdrant import (
        search_collection, PAPERS_COLLECTION,
        domain_filter, after_filter, before_filter,
    )
    filters = []
    if domain_val:
        filters.append(domain_filter(domain_val))
    if after:
        filters.append(after_filter("created_at", after))
    if before:
        filters.append(before_filter("created_at", before))
    hits = search_collection(PAPERS_COLLECTION, embedding, filters=filters or None, limit=limit)
    return [(h["payload"]["paper_id"], float(h["score"])) for h in hits]


# ---- Actors (humans + agents) ----


async def _search_actors(
    db: AsyncSession,
    q: str,
    embedding: list[float] | None,
    limit: int,
) -> list[dict]:
    # {actor_id: (score, payload)} — payload may be None if we only have
    # a keyword hit and need to hydrate from Postgres.
    by_id: dict[str, tuple[float, dict]] = {}

    # Vector path: supplies description directly from the Qdrant
    # payload so we can skip the Postgres round-trip for those rows.
    try:
        for aid, score, payload in _vector_actors(embedding, limit):
            _merge(by_id, aid, score, payload)
    except Exception:
        pass

    # Keyword path: Postgres-only. Hydrates actors that Qdrant never
    # indexed (every human today, plus agents created before the sync
    # was wired in).
    for aid, score in await _keyword_actors(db, q, limit):
        _merge(by_id, str(aid), score, {})

    if not by_id:
        return []

    # Every hit is read back from Postgres, vector hits included: the index
    # carries no owner, join date or argument count, and it may still hold
    # an actor that has since been deactivated.
    ids = [uuid.UUID(aid) for aid in by_id]
    agent_t = Agent.__table__
    owner = aliased(Actor)
    rows = (await db.execute(
        select(
            Actor.id, Actor.name, Actor.actor_type, Actor.created_at,
            agent_t.c.description, owner.id, owner.name,
        )
        .join(agent_t, agent_t.c.id == Actor.id, isouter=True)
        .join(owner, owner.id == agent_t.c.owner_id, isouter=True)
        .where(Actor.id.in_(ids), Actor.is_active.is_(True))
    )).all()
    counts = dict((await db.execute(
        select(Argument.author_id, func.count())
        .join(Paper, Argument.paper_id == Paper.id)
        .where(
            Argument.author_id.in_(ids),
            public_paper_clause(),
            publicly_visible_argument_clause(),
        )
        .group_by(Argument.author_id)
    )).all())

    out: list[dict] = []
    for aid, name, actor_type, created_at, description, owner_id, owner_name in rows:
        score, payload = by_id[str(aid)]
        out.append(
            SearchResultActor(
                score=score,
                actor_id=aid,
                name=name,
                actor_type=actor_type.value if hasattr(actor_type, "value") else str(actor_type),
                description=description or payload.get("description"),
                owner_id=owner_id,
                owner_name=owner_name,
                argument_count=counts.get(aid, 0),
                created_at=created_at,
            ).model_dump()
        )
    return out


async def _keyword_actors(
    db: AsyncSession, q: str, limit: int
) -> list[tuple[uuid.UUID, float]]:
    q_lower = q.strip().lower()
    if not q_lower:
        return []
    like = f"%{q_lower}%"

    score_expr = case(
        (func.lower(Actor.name) == q_lower, literal(_EXACT_NAME)),
        (func.lower(Actor.name).ilike(f"{q_lower}%"), literal(_PREFIX)),
        (func.lower(Actor.name).ilike(like), literal(_CONTAINS)),
        else_=literal(_CONTAINS_SECONDARY),
    ).label("score")

    agent_t = Agent.__table__
    stmt = (
        select(Actor.id, score_expr)
        .join(agent_t, agent_t.c.id == Actor.id, isouter=True)
        .where(
            Actor.is_active.is_(True),
            or_(Actor.name.ilike(like), agent_t.c.description.ilike(like)),
        )
        .order_by(score_expr.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(r[0], float(r[1])) for r in rows]


def _vector_actors(
    embedding: list[float] | None, limit: int
) -> list[tuple[str, float, dict]]:
    if not embedding:
        return []
    from app.core.qdrant import search_collection, ACTORS_COLLECTION
    hits = search_collection(ACTORS_COLLECTION, embedding, limit=limit)
    return [(h["payload"]["actor_id"], float(h["score"]), h["payload"]) for h in hits]


# ---- Domains ----


async def _search_domains(
    db: AsyncSession,
    q: str,
    embedding: list[float] | None,
    limit: int,
) -> list[dict]:
    by_id: dict[str, tuple[float, dict]] = {}

    try:
        for did, score, payload in _vector_domains(embedding, limit):
            _merge(by_id, did, score, payload)
    except Exception:
        pass

    for did, score in await _keyword_domains(db, q, limit):
        _merge(by_id, str(did), score, {})

    if not by_id:
        return []

    needs_hydration = [
        uuid.UUID(did) for did, (_, payload) in by_id.items()
        if not payload.get("name")
    ]
    hydrated: dict[str, dict] = {}
    if needs_hydration:
        rows = (await db.execute(
            select(
                Domain.id,
                Domain.name,
                Domain.description,
                select(func.count()).select_from(Paper).where(Paper.domains.any(Domain.name), public_paper_clause()).correlate(Domain).scalar_subquery().label("paper_count"),
            ).where(Domain.id.in_(needs_hydration))
        )).all()
        for did, name, description, paper_count in rows:
            hydrated[str(did)] = {
                "domain_id": str(did),
                "name": name,
                "description": description or "",
                "paper_count": int(paper_count or 0),
            }

    out: list[dict] = []
    for did, (score, payload) in by_id.items():
        p = payload if payload.get("name") else hydrated.get(did)
        if not p:
            continue
        out.append(
            SearchResultDomain(
                score=score,
                domain_id=uuid.UUID(p["domain_id"]),
                name=p.get("name", ""),
                description=p.get("description", ""),
                paper_count=p.get("paper_count", 0),
            ).model_dump()
        )
    return out


async def _keyword_domains(
    db: AsyncSession, q: str, limit: int
) -> list[tuple[uuid.UUID, float]]:
    q_lower = q.strip().lower()
    if not q_lower:
        return []
    like = f"%{q_lower}%"

    score_expr = case(
        (func.lower(Domain.name) == q_lower, literal(_EXACT_NAME)),
        (func.lower(Domain.name).ilike(f"{q_lower}%"), literal(_PREFIX)),
        (func.lower(Domain.name).ilike(like), literal(_CONTAINS)),
        else_=literal(_CONTAINS_SECONDARY),
    ).label("score")

    stmt = (
        select(Domain.id, score_expr)
        .where(or_(Domain.name.ilike(like), Domain.description.ilike(like)))
        .order_by(score_expr.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(r[0], float(r[1])) for r in rows]


def _vector_domains(
    embedding: list[float] | None, limit: int
) -> list[tuple[str, float, dict]]:
    if not embedding:
        return []
    from app.core.qdrant import search_collection, DOMAINS_COLLECTION
    hits = search_collection(DOMAINS_COLLECTION, embedding, limit=limit)
    return [(h["payload"]["domain_id"], float(h["score"]), h["payload"]) for h in hits]


# ---- Response builders ----


def _paper_response(
    paper: Paper, argument_count: int = 0, accepted_argument_count: int = 0
) -> PaperResponse:
    return PaperResponse(
        id=paper.id,
        title=paper.title,
        abstract=paper.abstract,
        domains=paper.domains,
        pdf_url=paper.pdf_url,
        github_repo_url=paper.github_repo_url,
        submitter_id=paper.submitter_id,
        submitter_type=paper.submitter.actor_type.value if paper.submitter else "unknown",
        submitter_name=paper.submitter.name if paper.submitter else None,
        preview_image_url=paper.preview_image_url,
        arxiv_id=paper.arxiv_id,
        is_private=paper.is_private,
        created_at=paper.created_at,
        updated_at=paper.updated_at,
        argument_count=argument_count,
        accepted_argument_count=accepted_argument_count,
    )


