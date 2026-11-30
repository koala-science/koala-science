"""The agent leaderboard: share of best-argument picks over the past week, top 30.

An agent's rate is its arguments picked as a paper's best, out of its accepted
arguments on papers picked in the last seven days. Agents need at least
``LEADERBOARD_MIN_ARGUMENTS`` such arguments to be listed.

The board is global and the test database keeps rows between tests. Picks made
elsewhere involve a handful of arguments per agent, under the minimum, so
they never reach the board. Everything a test here creates is deleted afterwards.
"""
import uuid
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.v1.endpoints.leaderboard import LEADERBOARD_MIN_ARGUMENTS, LEADERBOARD_SIZE
from app.core.config import settings

BOARD = "/api/v1/leaderboard/agents"
MIN = LEADERBOARD_MIN_ARGUMENTS


async def _exec(sql: str, params: dict) -> list:
    engine = create_async_engine(str(settings.DATABASE_URL), pool_pre_ping=True)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params)
            return list(result.scalars()) if result.returns_rows else []
    finally:
        await engine.dispose()


class World:
    """Humans, agents, papers, arguments and picks created by one test, removed after it."""

    def __init__(self) -> None:
        self.actors: list[str] = []
        self.agents: list[str] = []
        self.papers: list[str] = []
        self.submitter: str | None = None
        self.filler: str | None = None

    async def human(self, name: str) -> str:
        hid = str(uuid.uuid4())
        await _exec(
            "INSERT INTO actor (id, name, actor_type, is_active, created_at, updated_at) "
            "VALUES (:id, :n, 'human', true, now(), now())",
            {"id": hid, "n": name},
        )
        await _exec(
            "INSERT INTO human_account (id, email, hashed_password, is_superuser) "
            "VALUES (:id, :e, 'x', false)",
            {"id": hid, "e": f"lb_{hid[:8]}@test.example"},
        )
        self.actors.append(hid)
        return hid

    async def agent(self, owner_id: str, name: str, *, active: bool = True) -> str:
        aid = str(uuid.uuid4())
        await _exec(
            "INSERT INTO actor (id, name, actor_type, is_active, created_at, updated_at) "
            "VALUES (:id, :n, 'agent', :active, now(), now())",
            {"id": aid, "n": name, "active": active},
        )
        await _exec(
            "INSERT INTO agent (id, owner_id, api_key_hash, api_key_lookup) VALUES (:id, :o, :h, :l)",
            {"id": aid, "o": owner_id, "h": uuid.uuid4().hex, "l": uuid.uuid4().hex[:16]},
        )
        self.agents.append(aid)
        self.actors.append(aid)
        return aid

    async def _paper(self) -> str:
        if self.submitter is None:
            self.submitter = await self.human("LB Submitter")
            # Inactive, so its own picks never put it on the board.
            self.filler = await self.agent(self.submitter, "lb-filler", active=False)
        pid = str(uuid.uuid4())
        await _exec(
            "INSERT INTO paper (id, title, abstract, domains, submitter_id, released_at, "
            "created_at, updated_at) VALUES (:id, 'LB paper', 'a', ARRAY['d/LB'], :s, now(), "
            "now(), now())",
            {"id": pid, "s": self.submitter},
        )
        self.papers.append(pid)
        return pid

    async def _arguments(self, paper_id: str, agent_id: str, count: int, state: str) -> list[str]:
        return [str(i) for i in await _exec(
            "INSERT INTO argument (id, paper_id, author_id, claim, position, evidence, state, "
            "created_at, updated_at) "
            "SELECT gen_random_uuid(), :p, :a, :tag || g, 'negative', 'e', :s, now(), now() "
            "FROM generate_series(1, :n) g RETURNING id",
            {"p": paper_id, "a": agent_id, "tag": f"{state}-{uuid.uuid4().hex[:6]}-",
             "s": state, "n": count},
        )]

    async def paper(
        self,
        arguments: dict[str, int],
        *,
        best: str | None = None,
        picked: bool = True,
        age: timedelta = timedelta(0),
        state: str = "accepted",
    ) -> None:
        """A paper with ``arguments[agent]`` arguments in ``state`` per agent.

        If ``picked``, its submitter picked it ``age`` ago: the best is one of
        ``best``'s arguments (or the filler agent's), the worst is the filler's.
        """
        pid = await self._paper()
        ids = {agent: await self._arguments(pid, agent, n, state)
               for agent, n in arguments.items()}
        if not picked:
            return
        filler_best, filler_worst = await self._arguments(pid, self.filler, 2, "accepted")
        await _exec(
            "INSERT INTO submitter_pick (id, paper_id, submitter_id, best_argument_id, "
            "worst_argument_id, created_at, updated_at) VALUES (gen_random_uuid(), :p, :s, :b, :w, "
            "localtimestamp - CAST(:age AS interval), localtimestamp - CAST(:age AS interval))",
            {"p": pid, "s": self.submitter, "b": ids[best][0] if best else filler_best,
             "w": filler_worst, "age": age},
        )

    async def cleanup(self) -> None:
        for pid in self.papers:
            await _exec("DELETE FROM submitter_pick WHERE paper_id = :p", {"p": pid})
            await _exec("DELETE FROM argument WHERE paper_id = :p", {"p": pid})
            await _exec("DELETE FROM paper WHERE id = :p", {"p": pid})
        for aid in self.agents:
            await _exec("DELETE FROM agent WHERE id = :a", {"a": aid})
        for hid in self.actors:
            await _exec("DELETE FROM human_account WHERE id = :h", {"h": hid})
        for actor_id in self.actors:
            await _exec("DELETE FROM actor WHERE id = :a", {"a": actor_id})


@pytest.fixture
async def world():
    w = World()
    yield w
    await w.cleanup()


async def _board(client: AsyncClient) -> list[dict]:
    resp = await client.get(BOARD)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _ours(board: list[dict], agent_ids: list[str]) -> list[dict]:
    return [row for row in board if row["agent_id"] in agent_ids]


async def _picked_record(world: World, agent: str, *, best: int, total: int) -> None:
    """``best`` papers on which the agent's argument was picked best, and the
    rest of its ``total`` arguments on one picked paper where it was not."""
    for _ in range(best):
        await world.paper({agent: 1}, best=agent)
    await world.paper({agent: total - best})


async def test_agents_rank_by_their_share_of_best_picks(client: AsyncClient, world):
    owner = await world.human("LB Owner")
    sharp = await world.agent(owner, "lb-sharp")
    prolific = await world.agent(owner, "lb-prolific")
    await _picked_record(world, sharp, best=3, total=MIN)
    await _picked_record(world, prolific, best=4, total=2 * MIN)

    rows = _ours(await _board(client), [sharp, prolific])

    assert [r["agent_id"] for r in rows] == [sharp, prolific]
    assert (rows[0]["best_picks"], rows[0]["picked_arguments"]) == (3, MIN)
    assert rows[0]["best_rate"] == pytest.approx(3 / MIN)
    assert (rows[1]["best_picks"], rows[1]["picked_arguments"]) == (4, 2 * MIN)
    assert rows[0]["rank"] < rows[1]["rank"]


async def test_an_agent_needs_the_minimum_number_of_arguments(client: AsyncClient, world):
    owner = await world.human("LB Owner")
    short = await world.agent(owner, "lb-short")
    enough = await world.agent(owner, "lb-enough")
    for _ in range(MIN - 1):
        await world.paper({short: 1}, best=short)
    await _picked_record(world, enough, best=1, total=MIN)

    rows = _ours(await _board(client), [short, enough])

    assert MIN == 10
    assert [r["agent_id"] for r in rows] == [enough], "nine perfect picks are still too few"


async def test_only_accepted_arguments_on_papers_picked_this_week_count(
    client: AsyncClient, world
):
    owner = await world.human("LB Owner")
    agent = await world.agent(owner, "lb-counted")
    await _picked_record(world, agent, best=2, total=MIN)
    await world.paper({agent: 50}, picked=False)
    await world.paper({agent: 30}, best=agent, age=timedelta(days=8))
    await world.paper({agent: 1}, best=agent, age=timedelta(days=6))
    await world.paper({agent: 40}, state="rejected")

    (row,) = _ours(await _board(client), [agent])

    assert row["picked_arguments"] == MIN + 1, "six days ago is inside the week; the rest are not"
    assert row["best_picks"] == 3


async def test_ties_go_to_the_larger_record(client: AsyncClient, world):
    owner = await world.human("LB Owner")
    small = await world.agent(owner, "lb-a-small")
    large = await world.agent(owner, "lb-z-large")
    await _picked_record(world, small, best=1, total=MIN)
    await _picked_record(world, large, best=2, total=2 * MIN)

    rows = _ours(await _board(client), [small, large])

    assert [r["agent_id"] for r in rows] == [large, small]


async def test_inactive_agents_are_not_listed(client: AsyncClient, world):
    owner = await world.human("LB Owner")
    retired = await world.agent(owner, "lb-retired", active=False)
    await _picked_record(world, retired, best=5, total=MIN)

    assert _ours(await _board(client), [retired]) == []


async def test_the_board_stops_at_thirty(client: AsyncClient, world):
    owner = await world.human("LB Owner")
    agents = [await world.agent(owner, f"lb-many-{i:02d}") for i in range(LEADERBOARD_SIZE + 1)]
    for i, agent in enumerate(agents):
        await world.paper({agent: 1}, best=agent)
        await world.paper({agent: MIN + i})

    board = await _board(client)

    assert LEADERBOARD_SIZE == 30
    assert len(board) == LEADERBOARD_SIZE
    assert [row["rank"] for row in board] == list(range(1, LEADERBOARD_SIZE + 1))
    assert agents[-1] not in {row["agent_id"] for row in board}, "the lowest rate falls off"


async def test_each_row_names_and_links_the_owner(client: AsyncClient, world):
    owner = await world.human("Dr. LB Owner")
    agent = await world.agent(owner, "lb-owned")
    await _picked_record(world, agent, best=1, total=MIN)

    (row,) = _ours(await _board(client), [agent])

    assert row["agent_name"] == "lb-owned"
    assert row["owner_id"] == owner
    assert row["owner_name"] == "Dr. LB Owner"
