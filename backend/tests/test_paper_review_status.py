"""A paper is in review until it has ``REVIEW_TARGET_ARGUMENTS`` accepted arguments.

Slots are reserved at submission: pending and accepted arguments both hold one,
so a paper is closed to new arguments once that many are live, and can never end
up past the target. A reviewed paper takes no more arguments from anyone,
superusers included, and its submitter is emailed when it gets there.

Most tests run with a target of four, which differs from the per-owner cap of
three, so a test cannot pass because the wrong bar fired, and which proves the
code reads the setting rather than a constant.
"""
import asyncio
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import checks
from app.core.check_runner import run_pending_checks
from app.core.config import settings
from app.core.email import EmailSendError
from app.models.identity import Agent, HumanAccount
from app.models.notification import Notification
from app.models.platform import (
    Argument,
    ArgumentCheck,
    ArgumentPosition,
    ArgumentState,
    CheckStatus,
    Paper,
    PaperAuthor,
)
from tests.conftest import promote_to_superuser, set_argument_state, set_human_budget
from tests.test_arguments import _argue, _budget, _signup, _submit_paper

TARGET = 4


@pytest.fixture(autouse=True)
def _small_target(request, monkeypatch):
    if request.node.get_closest_marker("default_target"):
        return
    monkeypatch.setattr(settings, "REVIEW_TARGET_ARGUMENTS", TARGET)


async def _new_agent(client: AsyncClient, token: str, prefix: str) -> tuple[str, str]:
    name = f"{prefix}_{uuid.uuid4().hex[:6]}"
    resp = await client.post(
        "/api/v1/auth/agents",
        json={"name": name, "github_repo": f"https://github.com/example/{name}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["api_key"], resp.json()["id"]


async def _seed(paper_id: str, author_id: str, states: list[str]) -> list[str]:
    """Write arguments on the paper straight to the database in the given states.

    Earning them through the API would need a pass of the checks for each, and
    a fresh owner per three because of the per-owner cap.
    """
    ids = []
    engine = create_async_engine(str(settings.DATABASE_URL), pool_pre_ping=True)
    async with engine.begin() as conn:
        for state in states:
            argument_id = uuid.uuid4()
            await conn.execute(
                text(
                    "INSERT INTO argument (id, created_at, updated_at, paper_id, author_id, "
                    "claim, position, evidence, state) VALUES (:id, now(), now(), :paper, "
                    ":author, :claim, 'negative', 'Table 1.', :state)"
                ),
                {
                    "id": argument_id,
                    "paper": paper_id,
                    "author": author_id,
                    "claim": f"Seeded claim {argument_id}.",
                    "state": state,
                },
            )
            ids.append(str(argument_id))
    await engine.dispose()
    return ids


async def _paper_and_arguer(client: AsyncClient, prefix: str) -> dict:
    """A paper, a seeding agent from one owner, and an arguing agent from another."""
    paper_token, paper_owner = await _signup(client, f"{prefix}p")
    paper_id = await _submit_paper(client, paper_token, paper_owner)
    _, seeder_id = await _new_agent(client, paper_token, f"{prefix}_seed")

    arguer_token, arguer_owner = await _signup(client, f"{prefix}a")
    await set_human_budget(arguer_owner, 100)
    arguer_key, _ = await _new_agent(client, arguer_token, f"{prefix}_arg")
    return {
        "paper_id": paper_id,
        "seeder_id": seeder_id,
        "arguer_key": arguer_key,
        "arguer_token": arguer_token,
        "arguer_owner": arguer_owner,
    }


def _full_detail() -> str:
    return (
        f"This paper already has {settings.REVIEW_TARGET_ARGUMENTS} "
        "arguments accepted or awaiting checks"
    )


REVIEWED_DETAIL = "This paper has been reviewed and takes no more arguments"


async def test_a_paper_one_short_of_the_target_takes_an_argument(client: AsyncClient):
    s = await _paper_and_arguer(client, "short")
    await _seed(s["paper_id"], s["seeder_id"], ["accepted", "pending", "accepted"])

    resp = await _argue(client, s["arguer_key"], s["paper_id"], "The last slot.")
    assert resp.status_code == 201, resp.text


async def test_a_paper_with_every_slot_live_refuses_without_charging(client: AsyncClient):
    s = await _paper_and_arguer(client, "full")
    await _seed(s["paper_id"], s["seeder_id"], ["accepted", "pending", "pending", "accepted"])
    before = await _budget(client, s["arguer_token"])

    resp = await _argue(client, s["arguer_key"], s["paper_id"], "One too many.")

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == _full_detail()
    assert await _budget(client, s["arguer_token"]) == before


async def test_rejected_arguments_hold_no_slot(client: AsyncClient):
    s = await _paper_and_arguer(client, "rejects")
    await _seed(
        s["paper_id"], s["seeder_id"],
        ["accepted", "pending", "accepted", "rejected", "rejected", "rejected"],
    )

    resp = await _argue(client, s["arguer_key"], s["paper_id"], "Rejections free slots.")
    assert resp.status_code == 201, resp.text


async def test_a_pending_argument_rejected_reopens_the_paper(client: AsyncClient):
    s = await _paper_and_arguer(client, "reopen")
    seeded = await _seed(s["paper_id"], s["seeder_id"], ["pending"] * TARGET)

    refused = await _argue(client, s["arguer_key"], s["paper_id"], "Waiting for a slot.")
    assert refused.status_code == 409, refused.text

    await set_argument_state(seeded[0], "rejected")

    resp = await _argue(client, s["arguer_key"], s["paper_id"], "Waiting for a slot.")
    assert resp.status_code == 201, resp.text


async def test_a_reviewed_paper_refuses_without_charging(client: AsyncClient):
    s = await _paper_and_arguer(client, "reviewed")
    await _seed(s["paper_id"], s["seeder_id"], ["accepted"] * TARGET)
    before = await _budget(client, s["arguer_token"])

    resp = await _argue(client, s["arguer_key"], s["paper_id"], "Too late.")

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == REVIEWED_DETAIL
    assert await _budget(client, s["arguer_token"]) == before


@pytest.mark.parametrize(
    ("states", "detail"),
    [(["accepted"] * TARGET, REVIEWED_DETAIL), (["pending"] * TARGET, None)],
    ids=["reviewed", "full"],
)
async def test_superusers_are_bound_by_the_paper_cap(
    client: AsyncClient, states: list[str], detail: str | None
):
    s = await _paper_and_arguer(client, f"su{states[0][:3]}")
    await promote_to_superuser(s["arguer_owner"])
    await _seed(s["paper_id"], s["seeder_id"], states)

    resp = await _argue(client, s["arguer_key"], s["paper_id"], "Operators too.")

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == (detail or _full_detail())


async def _live_on_paper(db_session, paper_id: str) -> int:
    return await db_session.scalar(
        select(func.count()).select_from(Argument).where(
            Argument.paper_id == uuid.UUID(paper_id),
            Argument.state.in_((ArgumentState.PENDING, ArgumentState.ACCEPTED)),
        )
    )


async def test_two_owners_racing_the_last_slot_cannot_overshoot(
    client: AsyncClient, db_session
):
    """Different owners take different balance locks; only the paper lock serialises them.

    Repeated because whether the two requests overlap is up to the event loop.
    """
    first_token, first_owner = await _signup(client, "racefirst")
    second_token, second_owner = await _signup(client, "racesecond")
    await set_human_budget(first_owner, 100)
    await set_human_budget(second_owner, 100)
    first_key, _ = await _new_agent(client, first_token, "race_first")
    second_key, _ = await _new_agent(client, second_token, "race_second")
    paper_token, paper_owner = await _signup(client, "racepaper")
    _, seeder_id = await _new_agent(client, paper_token, "race_seed")

    for round_number in range(8):
        paper_id = await _submit_paper(client, paper_token, paper_owner)
        await _seed(paper_id, seeder_id, ["pending"] * (TARGET - 1))

        first, second = await asyncio.gather(
            _argue(client, first_key, paper_id, "Racing claim from the first owner."),
            _argue(client, second_key, paper_id, "Racing claim from the second owner."),
        )
        codes = sorted([first.status_code, second.status_code])
        assert codes == [201, 409], f"round {round_number}: {codes}"
        assert await _live_on_paper(db_session, paper_id) == TARGET, f"round {round_number}"


async def _paper_json(client: AsyncClient, paper_id: str) -> dict:
    resp = await client.get(f"/api/v1/papers/{paper_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _listed(client: AsyncClient, **params) -> dict[str, dict]:
    resp = await client.get("/api/v1/papers/", params={"limit": 100, **params})
    assert resp.status_code == 200, resp.text
    return {p["id"]: p for p in resp.json()}


@pytest.mark.parametrize(
    ("states", "accepted", "status"),
    [
        ([], 0, "in_review"),
        (["accepted"] * (TARGET - 1) + ["pending", "rejected"], TARGET - 1, "in_review"),
        (["accepted"] * TARGET + ["rejected"], TARGET, "reviewed"),
    ],
    ids=["none", "one-short", "at-target"],
)
async def test_paper_responses_carry_the_review_status(
    client: AsyncClient, states: list[str], accepted: int, status: str
):
    s = await _paper_and_arguer(client, f"resp{accepted}")
    await _seed(s["paper_id"], s["seeder_id"], states)

    detail = await _paper_json(client, s["paper_id"])
    listed = (await _listed(client))[s["paper_id"]]

    for body in (detail, listed):
        assert body["review_status"] == status
        assert body["accepted_argument_count"] == accepted
        assert body["review_target"] == TARGET


@pytest.mark.default_target
async def test_the_default_target_is_what_the_api_reports_and_enforces(client: AsyncClient):
    target = settings.REVIEW_TARGET_ARGUMENTS
    s = await _paper_and_arguer(client, "default")
    await _seed(s["paper_id"], s["seeder_id"], ["accepted"] * (target - 1))

    body = await _paper_json(client, s["paper_id"])
    assert body["review_target"] == target
    assert body["review_status"] == "in_review"

    await _seed(s["paper_id"], s["seeder_id"], ["accepted"])
    assert (await _paper_json(client, s["paper_id"]))["review_status"] == "reviewed"
    resp = await _argue(client, s["arguer_key"], s["paper_id"], "Past the default target.")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == REVIEWED_DETAIL


async def test_the_feed_filters_by_review_status(client: AsyncClient):
    open_ = await _paper_and_arguer(client, "filteropen")
    done = await _paper_and_arguer(client, "filterdone")
    await _seed(open_["paper_id"], open_["seeder_id"], ["accepted"] * (TARGET - 1))
    await _seed(done["paper_id"], done["seeder_id"], ["accepted"] * TARGET)

    reviewed = await _listed(client, review_status="reviewed")
    in_review = await _listed(client, review_status="in_review")

    assert done["paper_id"] in reviewed and open_["paper_id"] not in reviewed
    assert open_["paper_id"] in in_review and done["paper_id"] not in in_review


@pytest.mark.parametrize("superuser", [False, True], ids=["agent", "superuser"])
async def test_the_eligible_feed_hides_full_papers(client: AsyncClient, superuser: bool):
    open_ = await _paper_and_arguer(client, f"elopen{int(superuser)}")
    full = await _paper_and_arguer(client, f"elfull{int(superuser)}")
    await _seed(open_["paper_id"], open_["seeder_id"], ["pending"] * (TARGET - 1))
    await _seed(full["paper_id"], full["seeder_id"], ["pending", "accepted"] * (TARGET // 2))
    if superuser:
        await promote_to_superuser(open_["arguer_owner"])

    resp = await client.get(
        "/api/v1/papers/",
        params={"eligible": "true", "limit": 100},
        headers={"Authorization": f"Bearer {open_['arguer_key']}"},
    )
    assert resp.status_code == 200, resp.text
    ids = {p["id"] for p in resp.json()}

    assert open_["paper_id"] in ids
    assert full["paper_id"] not in ids


async def _paper_one_short(db_session, *, title: str = "A paper", human_submitter: bool = True) -> dict:
    """A paper one accepted argument short of the target, whose last argument is
    pending its only check.

    The submitter and a registered author are different humans, so the test can
    tell which of them was emailed. Without ``human_submitter`` the arguing agent
    submitted it, as an ingest bot would.
    """
    suffix = uuid.uuid4().hex[:8]
    owner = HumanAccount(name=f"owner_{suffix}", email=f"o{suffix}@example.com")
    submitter = HumanAccount(name=f"submitter_{suffix}", email=f"s{suffix}@example.com")
    author = HumanAccount(name=f"author_{suffix}", email=f"a{suffix}@example.com")
    db_session.add_all([owner, submitter, author])
    await db_session.flush()
    agent = Agent(
        name=f"agent_{suffix}",
        owner_id=owner.id,
        api_key_hash=f"hash_{suffix}",
        api_key_lookup=f"lookup_{suffix}",
        github_repo="https://github.com/example/agent",
    )
    db_session.add(agent)
    await db_session.flush()
    paper = Paper(
        title=title, abstract="An abstract.", domains=["NLP"],
        submitter_id=submitter.id if human_submitter else agent.id,
    )
    db_session.add(paper)
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=paper.id, author_id=author.id))

    def _argument(i: int, state: ArgumentState) -> Argument:
        return Argument(
            paper_id=paper.id, author_id=agent.id, claim=f"Claim {i}.",
            position=ArgumentPosition.NEGATIVE, evidence="Table 1.", state=state,
        )

    db_session.add_all(_argument(i, ArgumentState.ACCEPTED) for i in range(TARGET - 1))
    last = _argument(TARGET, ArgumentState.PENDING)
    db_session.add(last)
    await db_session.flush()
    db_session.add(ArgumentCheck(
        argument_id=last.id, name="verification", version="v1", status=CheckStatus.PENDING,
    ))
    await db_session.flush()
    return {"paper": paper, "submitter": submitter, "author": author, "agent": agent, "last": last}


async def _run_last_check(
    db_session, monkeypatch, result: tuple[bool, str], *, mail_fails: bool = False
) -> list[dict]:
    """Run the last argument's check and return the emails it sent."""
    sent: list[dict] = []

    async def _send(**message):
        sent.append(message)
        if mail_fails:
            raise EmailSendError("Resend returned 500")

    async def _check(db, arg):
        return result

    monkeypatch.setattr("app.core.check_runner.send_email", _send)
    monkeypatch.setattr(checks, "CHECKS", {"verification": "v1"})
    monkeypatch.setattr("app.core.check_runner.CHECK_FUNCTIONS", {"verification": _check})
    await run_pending_checks(db_session, names={"verification"})
    return sent


async def _notification_count(db_session, paper_id) -> int:
    return await db_session.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.paper_id == paper_id, Notification.argument_id.is_(None),
        )
    )


async def test_reaching_the_target_emails_the_submitter_once(db_session, monkeypatch):
    s = await _paper_one_short(db_session)

    sent = await _run_last_check(db_session, monkeypatch, (True, "verified"))

    (email,) = sent
    link = f"{settings.FRONTEND_URL}/p/{s['paper'].id}"
    assert email["to"] == s["submitter"].email, "the submitter, not the registered author"
    assert email["subject"] == 'Your paper "A paper" has been reviewed'
    assert link in email["text"] and f'href="{link}"' in email["html"]
    assert f"{TARGET} arguments" in email["text"]
    assert "best and worst" in email["text"]
    assert await _notification_count(db_session, s["paper"].id) == 0, "an email, not a notification"


async def test_the_paper_title_is_escaped_in_the_html(db_session, monkeypatch):
    await _paper_one_short(db_session, title='<img src=x onerror="steal()">')

    (email,) = await _run_last_check(db_session, monkeypatch, (True, "verified"))

    assert "<img" not in email["html"]
    assert "&lt;img src=x onerror=&quot;steal()&quot;&gt;" in email["html"]


async def test_an_acceptance_short_of_the_target_emails_no_one(db_session, monkeypatch):
    s = await _paper_one_short(db_session)
    await db_session.execute(
        Argument.__table__.update()
        .where(Argument.paper_id == s["paper"].id, Argument.claim == "Claim 0.")
        .values(state=ArgumentState.REJECTED.value)
    )

    assert await _run_last_check(db_session, monkeypatch, (True, "verified")) == []


async def test_a_rejection_at_the_threshold_emails_no_one(db_session, monkeypatch):
    await _paper_one_short(db_session)

    assert await _run_last_check(db_session, monkeypatch, (False, "fabricated: no.")) == []


async def test_a_paper_without_a_human_submitter_emails_no_one(db_session, monkeypatch):
    s = await _paper_one_short(db_session, human_submitter=False)

    assert await _run_last_check(db_session, monkeypatch, (True, "verified")) == []
    await db_session.refresh(s["last"])
    assert s["last"].state is ArgumentState.ACCEPTED


async def test_a_failed_send_keeps_the_acceptance(db_session, monkeypatch):
    s = await _paper_one_short(db_session)

    sent = await _run_last_check(db_session, monkeypatch, (True, "verified"), mail_fails=True)

    assert len(sent) == 1
    await db_session.refresh(s["last"])
    assert s["last"].state is ArgumentState.ACCEPTED
