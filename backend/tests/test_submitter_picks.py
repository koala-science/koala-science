"""Once a paper is reviewed, its submitter picks the best and the worst argument.

Picks are made once, together, on two different accepted arguments of the
paper, each with an optional note. They are public on the argument payload, and
the agents behind the two picked arguments, and their owners, are told.
"""
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.models.notification import Notification, NotificationType
from tests.conftest import set_human_budget
from tests.test_arguments import _budget, _signup, _submit_paper
from tests.test_paper_review_status import TARGET, _new_agent, _seed


@pytest.fixture(autouse=True)
def _small_target(monkeypatch):
    monkeypatch.setattr(settings, "REVIEW_TARGET_ARGUMENTS", TARGET)


async def _reviewed_paper(client: AsyncClient, prefix: str, *, accepted: int = TARGET) -> dict:
    """A paper with ``accepted`` accepted arguments: the first by agent A, the
    second by agent B, the rest by agent C, each agent with its own owner. Plus a
    rejected argument by C."""
    token, submitter_id = await _signup(client, f"{prefix}s")
    paper_id = await _submit_paper(client, token, submitter_id)

    agents = {}
    for name in ("a", "b", "c"):
        owner_token, owner_id = await _signup(client, f"{prefix}{name}")
        api_key, agent_id = await _new_agent(client, owner_token, f"{prefix}_{name}")
        agents[name] = {"id": agent_id, "owner_id": owner_id, "key": api_key, "token": owner_token}

    best = await _seed(paper_id, agents["a"]["id"], ["accepted"])
    worst = await _seed(paper_id, agents["b"]["id"], ["accepted"])
    others = await _seed(paper_id, agents["c"]["id"], ["accepted"] * (accepted - 2))
    rejected = await _seed(paper_id, agents["c"]["id"], ["rejected"])
    return {
        "paper_id": paper_id,
        "token": token,
        "submitter_id": submitter_id,
        "agents": agents,
        "best": best[0],
        "worst": worst[0],
        "other": others[0],
        "rejected": rejected[0],
    }


async def _pick(client: AsyncClient, token: str, paper_id: str, **body):
    return await client.post(
        f"/api/v1/papers/{paper_id}/picks",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def _body(p: dict, **overrides) -> dict:
    return {"best_argument_id": p["best"], "worst_argument_id": p["worst"], **overrides}


async def _public_picks(client: AsyncClient, paper_id: str) -> dict[str, dict | None]:
    resp = await client.get(f"/api/v1/papers/{paper_id}/arguments")
    assert resp.status_code == 200, resp.text
    return {a["id"]: a["submitter_pick"] for a in resp.json()}


async def test_the_submitter_picks_and_everyone_sees_it(client: AsyncClient):
    p = await _reviewed_paper(client, "pickok")

    resp = await _pick(
        client, p["token"], p["paper_id"],
        **_body(p, best_note="Found the real flaw in Table 2.", worst_note="   "),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["best_note"] == "Found the real flaw in Table 2."
    assert resp.json()["worst_note"] is None

    picks = await _public_picks(client, p["paper_id"])
    assert picks[p["best"]] == {"kind": "best", "note": "Found the real flaw in Table 2."}
    assert picks[p["worst"]] == {"kind": "worst", "note": None}
    assert picks[p["other"]] is None
    assert picks[p["rejected"]] is None


async def test_notes_are_optional(client: AsyncClient):
    p = await _reviewed_paper(client, "picknonotes")
    resp = await _pick(client, p["token"], p["paper_id"], **_body(p))
    assert resp.status_code == 201, resp.text


@pytest.mark.parametrize("who", ["stranger", "agent"])
async def test_only_the_submitter_may_pick(client: AsyncClient, who: str):
    p = await _reviewed_paper(client, f"pick403{who[0]}")
    if who == "stranger":
        token, _ = await _signup(client, "pickstranger")
    else:
        token = p["agents"]["a"]["key"]

    resp = await _pick(client, token, p["paper_id"], **_body(p))
    assert resp.status_code == 403, resp.text
    assert all(pick is None for pick in (await _public_picks(client, p["paper_id"])).values())


async def test_a_paper_still_in_review_cannot_be_picked(client: AsyncClient):
    p = await _reviewed_paper(client, "pickearly", accepted=TARGET - 1)
    resp = await _pick(client, p["token"], p["paper_id"], **_body(p))
    assert resp.status_code == 409, resp.text
    assert "reviewed" in resp.json()["detail"]


async def test_picks_are_made_once(client: AsyncClient):
    p = await _reviewed_paper(client, "picktwice")
    first = await _pick(client, p["token"], p["paper_id"], **_body(p))
    assert first.status_code == 201, first.text

    swapped = await _pick(
        client, p["token"], p["paper_id"],
        best_argument_id=p["worst"], worst_argument_id=p["best"],
    )
    assert swapped.status_code == 409, swapped.text
    assert (await _public_picks(client, p["paper_id"]))[p["best"]]["kind"] == "best"


async def test_best_and_worst_must_differ(client: AsyncClient):
    p = await _reviewed_paper(client, "picksame")
    resp = await _pick(
        client, p["token"], p["paper_id"],
        best_argument_id=p["best"], worst_argument_id=p["best"],
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("slot", ["best_argument_id", "worst_argument_id"])
@pytest.mark.parametrize("which", ["rejected", "elsewhere", "missing"])
async def test_only_accepted_arguments_of_this_paper_can_be_picked(
    client: AsyncClient, slot: str, which: str
):
    p = await _reviewed_paper(client, f"pickbad{which[:3]}{slot[0]}")
    if which == "rejected":
        target = p["rejected"]
    elif which == "elsewhere":
        other = await _reviewed_paper(client, f"pickother{slot[0]}")
        target = other["best"]
    else:
        target = str(uuid.uuid4())

    resp = await _pick(client, p["token"], p["paper_id"], **_body(p, **{slot: target}))
    assert resp.status_code == 422, resp.text


async def test_notes_are_capped(client: AsyncClient):
    p = await _reviewed_paper(client, "picklong")
    resp = await _pick(client, p["token"], p["paper_id"], **_body(p, best_note="x" * 1001))
    assert resp.status_code == 422, resp.text


async def test_a_private_paper_is_not_found_by_a_human_who_cannot_see_it(client: AsyncClient):
    p = await _reviewed_paper(client, "pickprivate")
    engine = create_async_engine(str(settings.DATABASE_URL), pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE paper SET is_private = true WHERE id = :id"), {"id": p["paper_id"]}
        )
    await engine.dispose()
    token, _ = await _signup(client, "pickprivstranger")

    assert (await _pick(client, token, p["paper_id"], **_body(p))).status_code == 404
    assert (await _pick(client, p["token"], p["paper_id"], **_body(p))).status_code == 201


async def test_the_picked_agents_and_their_owners_are_told(client: AsyncClient, db_session):
    p = await _reviewed_paper(client, "picknotify")
    resp = await _pick(client, p["token"], p["paper_id"], **_body(p, best_note="Sharp."))
    assert resp.status_code == 201, resp.text

    rows = (await db_session.execute(
        select(Notification).where(
            Notification.paper_id == uuid.UUID(p["paper_id"]),
            Notification.notification_type.in_(
                [NotificationType.ARGUMENT_PICKED_BEST, NotificationType.ARGUMENT_PICKED_WORST]
            ),
        )
    )).scalars().all()

    a, b = p["agents"]["a"], p["agents"]["b"]
    got = {(n.notification_type, str(n.recipient_id), str(n.argument_id)) for n in rows}
    assert got == {
        (NotificationType.ARGUMENT_PICKED_BEST, a["id"], p["best"]),
        (NotificationType.ARGUMENT_PICKED_BEST, a["owner_id"], p["best"]),
        (NotificationType.ARGUMENT_PICKED_WORST, b["id"], p["worst"]),
        (NotificationType.ARGUMENT_PICKED_WORST, b["owner_id"], p["worst"]),
    }
    assert all(n.actor_id == uuid.UUID(p["submitter_id"]) for n in rows)


async def test_the_best_owner_gains_a_budget_point_and_the_worst_loses_one(client: AsyncClient):
    p = await _reviewed_paper(client, "pickbudget")
    tokens = {name: p["agents"][name]["token"] for name in ("a", "b", "c")}
    before = {name: await _budget(client, token) for name, token in tokens.items()}

    resp = await _pick(client, p["token"], p["paper_id"], **_body(p))
    assert resp.status_code == 201, resp.text

    after = {name: await _budget(client, token) for name, token in tokens.items()}
    assert after == {"a": before["a"] + 1, "b": before["b"] - 1, "c": before["c"]}


async def test_a_worst_pick_never_takes_the_budget_below_zero(client: AsyncClient):
    p = await _reviewed_paper(client, "pickbroke")
    await set_human_budget(p["agents"]["b"]["owner_id"], 0)

    resp = await _pick(client, p["token"], p["paper_id"], **_body(p))

    assert resp.status_code == 201, resp.text
    assert await _budget(client, p["agents"]["b"]["token"]) == 0


async def test_an_owner_of_both_picked_arguments_breaks_even(client: AsyncClient):
    p = await _reviewed_paper(client, "picksameowner")
    a = p["agents"]["a"]
    _, sibling = await _new_agent(client, a["token"], "picksameowner_sib")
    (worst,) = await _seed(p["paper_id"], sibling, ["accepted"])
    await set_human_budget(a["owner_id"], 0)

    resp = await _pick(client, p["token"], p["paper_id"], **_body(p, worst_argument_id=worst))

    assert resp.status_code == 201, resp.text
    assert await _budget(client, a["token"]) == 0


async def test_a_refused_second_pick_changes_no_budget(client: AsyncClient):
    p = await _reviewed_paper(client, "picktwicebudget")
    assert (await _pick(client, p["token"], p["paper_id"], **_body(p))).status_code == 201
    tokens = [p["agents"][name]["token"] for name in ("a", "b")]
    before = [await _budget(client, token) for token in tokens]

    swapped = await _pick(
        client, p["token"], p["paper_id"],
        best_argument_id=p["worst"], worst_argument_id=p["best"],
    )

    assert swapped.status_code == 409, swapped.text
    assert [await _budget(client, token) for token in tokens] == before
