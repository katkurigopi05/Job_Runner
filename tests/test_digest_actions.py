"""The digest's to-do list: what is on it, in what order, and what is left out."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from packages.analytics import digest, funnel
from packages.analytics.actions import MAX_ACTIONS, OLD_POSTING_DAYS, Action, ordered
from packages.core.enums import ApplicationStatus, Outcome
from packages.core.models import Application, Match, Posting, Profile, Resume
from packages.core.models_career import CalendarEvent
from packages.core.models_tracking import ApplicationTask
from tests.test_analytics import _application, _owner

#: A Tuesday, 10:00 in California.
NOW = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)


async def _actions(session: AsyncSession, profile: Profile) -> dict[str, Action]:
    report = await digest.build(session, now=NOW, profile_id=str(profile.id))
    return {action.kind: action for action in report.actions}


async def _applied(session, owner, *, days_ago: int, **fields) -> Application:
    application = await _application(session, *owner, **fields)
    application.created_at = NOW - timedelta(days=days_ago)
    await session.flush()
    return application


async def _task(session, application: Application, kind: str, **fields) -> None:
    session.add(ApplicationTask(application_id=application.id, kind=kind, title=kind, **fields))
    await session.flush()


async def _saved(session, profile: Profile, *, days_old: int, **fields) -> Posting:
    values = {"title": "Data Engineer", "decision": "interested", **fields}
    decision, requires = values.pop("decision"), values.pop("requires", None)
    skills = {"required": [{"skill": key} for key in requires]} if requires else None
    posting = Posting(
        url=f"https://jobs.example.com/{uuid.uuid4().hex}",
        published_at=NOW - timedelta(days=days_old),
        requirements_json={"skills": skills} if skills else None,
        **values,
    )
    session.add(posting)
    await session.flush()
    session.add(Match(profile_id=profile.id, posting_id=posting.id, score=0.9, decision=decision))
    await session.flush()
    return posting


async def _resume(session, candidate, *lines: str) -> None:
    session.add(
        Resume(
            candidate_id=candidate.id,
            storage_ref=f"resumes/{uuid.uuid4().hex}",
            parsed_json={"raw_lines": list(lines)},
        )
    )
    await session.flush()


async def test_an_empty_week_has_no_actions(db_session) -> None:
    _, profile = await _owner(db_session)
    assert await _actions(db_session, profile) == {}


async def test_an_approval_is_counted_and_linked(db_session) -> None:
    owner = await _owner(db_session)
    for _ in range(2):
        await _applied(db_session, owner, days_ago=1, status=ApplicationStatus.NEEDS_REVIEW.value)

    action = (await _actions(db_session, owner[1]))["approvals"]

    assert (action.count, action.href) == (2, "/review")
    assert action.sentence == "2 applications are waiting for your approval."


async def test_silence_is_a_follow_up_and_then_no_answer(db_session) -> None:
    owner = await _owner(db_session)
    await _applied(db_session, owner, days_ago=20)
    await _applied(db_session, owner, days_ago=60)
    await _applied(db_session, owner, days_ago=20, outcome=Outcome.REJECTED.value)

    found = await _actions(db_session, owner[1])

    assert found["follow_ups"].sentence == "1 application is due a follow-up."
    assert found["no_answer"].count == 1


async def test_the_owners_own_follow_up_date_wins(db_session) -> None:
    """A date later than this week takes it off; one this week puts it on, once."""
    owner = await _owner(db_session)
    later = await _applied(db_session, owner, days_ago=20)
    await _task(db_session, later, "follow_up", due_at=NOW + timedelta(days=12))
    old = await _applied(db_session, owner, days_ago=60)
    await _task(db_session, old, "follow_up", due_at=NOW + timedelta(days=2))
    done = await _applied(db_session, owner, days_ago=3)
    await _task(db_session, done, "follow_up", due_at=NOW, completed_at=NOW)

    report = await digest.build(db_session, now=NOW, profile_id=str(owner[1].id))

    assert [(a.kind, a.count) for a in report.actions] == [("follow_ups", 1)]
    # The number on the card and the number in the sentence are one number.
    assert report.follow_ups_due == 1


async def test_an_interview_that_is_a_task_and_an_event_is_one(db_session) -> None:
    owner = await _owner(db_session)
    application = await _applied(db_session, owner, days_ago=9, outcome=Outcome.INTERVIEW.value)
    starts = NOW + timedelta(days=1)
    await _task(db_session, application, "interview", due_at=starts)
    db_session.add(
        CalendarEvent(
            uid="a",
            starts_at=starts,
            summary="Call",
            source="upload",
            application_id=application.id,
        )
    )
    # Not linked by the owner, so nothing says it is an interview.
    db_session.add(CalendarEvent(uid="b", starts_at=starts, summary="Dentist", source="upload"))
    await db_session.flush()

    action = (await _actions(db_session, owner[1]))["interview"]

    assert (action.count, action.sentence) == (1, "You have an interview tomorrow.")


async def test_interviews_past_far_off_or_after_a_rejection_are_left_out(db_session) -> None:
    owner = await _owner(db_session)
    for due, outcome in ((-1, None), (9, None), (2, Outcome.REJECTED.value)):
        application = await _applied(db_session, owner, days_ago=5, outcome=outcome)
        await _task(db_session, application, "interview", due_at=NOW + timedelta(days=due))

    assert "interview" not in await _actions(db_session, owner[1])


async def test_the_first_of_several_interviews_is_named_by_its_day_in_california(
    db_session,
) -> None:
    owner = await _owner(db_session)
    # 02:00 on the 25th in UTC is still the 24th in California.
    for due in (datetime(2026, 12, 25, 2, tzinfo=UTC), NOW + timedelta(days=5)):
        application = await _applied(db_session, owner, days_ago=5)
        await _task(db_session, application, "interview", due_at=due)

    action = (await _actions(db_session, owner[1]))["interview"]

    assert action.sentence == (
        "You have 2 interviews in the next 7 days, the first on Thursday 24 December."
    )


async def test_an_old_saved_job_is_listed_until_it_is_applied_to_or_closed(db_session) -> None:
    owner = await _owner(db_session)
    profile = owner[1]
    oldest = await _saved(db_session, profile, days_old=40, title="Platform Engineer")
    await _saved(db_session, profile, days_old=OLD_POSTING_DAYS)
    await _saved(db_session, profile, days_old=OLD_POSTING_DAYS - 1)
    await _saved(db_session, profile, days_old=40, decision="skipped")
    await _saved(db_session, profile, days_old=40, closed_at=NOW - timedelta(days=2))
    applied_to = await _saved(db_session, profile, days_old=40)
    application = await _applied(db_session, owner, days_ago=1)
    application.posting_id = applied_to.id
    await db_session.flush()

    action = (await _actions(db_session, profile))["saved_jobs"]

    assert action.count == 2
    assert "“Platform Engineer”" in action.sentence
    assert action.href == f"/postings/{oldest.id}"
    assert action.why == "1 job you saved closed in the last 7 days before you applied."


async def test_a_skill_many_matches_require_is_listed(db_session) -> None:
    candidate, profile = await _owner(db_session)
    await _resume(db_session, candidate, "Skills: Python, Docker")
    for _ in range(6):
        await _saved(db_session, profile, days_old=1, requires=["python", "kubernetes"])

    action = (await _actions(db_session, profile))["skill_gap"]

    assert action.count == 6
    assert action.sentence.startswith("6 of your best 6 matches require Kubernetes")


@pytest.mark.parametrize(
    ("asking", "others", "resume"),
    [
        (funnel.MEANINGFUL_SAMPLE - 1, 0, True),  # every match, and still too few
        (funnel.MEANINGFUL_SAMPLE - 1, 10, True),  # enough read, too few ask
        (funnel.MEANINGFUL_SAMPLE, 30, True),  # a small share of the matches
        (10, 0, False),  # no résumé to lack it
    ],
)
async def test_a_skill_too_few_ask_for_is_not_a_finding(
    db_session, asking: int, others: int, resume: bool
) -> None:
    candidate, profile = await _owner(db_session)
    if resume:
        await _resume(db_session, candidate, "Skills: Python")
    for skill, times in (("kubernetes", asking), ("python", others)):
        for _ in range(times):
            await _saved(db_session, profile, days_old=1, requires=[skill])

    assert "skill_gap" not in await _actions(db_session, profile)


def _action(kind: str, days: int) -> Action:
    return Action(kind, "s", 1, "w", "/x", "Open", days)  # type: ignore[arg-type]


def test_the_order_is_by_day_then_fixed_and_five_at_most() -> None:
    given = [
        _action("no_answer", 30),
        _action("skill_gap", 30),
        _action("saved_jobs", 7),
        _action("follow_ups", 3),
        _action("approvals", 1),
        _action("interview", 1),
    ]
    expected = ["interview", "approvals", "follow_ups", "saved_jobs", "skill_gap"]

    assert [a.kind for a in ordered(given)] == expected
    assert [a.kind for a in ordered(given[::-1])] == expected
    assert len(expected) == MAX_ACTIONS
    # An interview at the end of the week waits behind an approval.
    assert ordered([_action("interview", 6), _action("approvals", 1)])[0].kind == "approvals"


async def test_the_digest_only_reads(db_session) -> None:
    owner = await _owner(db_session)
    application = await _applied(db_session, owner, days_ago=20)
    await _task(db_session, application, "follow_up", due_at=NOW)

    assert await _actions(db_session, owner[1])

    assert not db_session.new and not db_session.dirty and not db_session.deleted


async def test_the_route_returns_the_actions(client: AsyncClient, worker_session) -> None:
    candidate, profile = await _owner(worker_session)
    await _application(
        worker_session, candidate, profile, status=ApplicationStatus.NEEDS_REVIEW.value
    )
    await worker_session.commit()

    [action] = (await client.get("/analytics/digest")).json()["actions"]

    assert set(action) == {"kind", "sentence", "count", "why", "href", "link_label"}
    assert (action["kind"], action["count"], action["href"]) == ("approvals", 1, "/review")
