"""Cross-check application counts and rates across analytics routes and chat assistant.

Hand-worked fixture: 12 made-up applications (all on ATS "greenhouse", one company).

#  Category                  status       reason             outcome      mail                src
-- ------------------------- ------------ ------------------ ------------ ------------------- -----
1  Never sent (review)       needs_review -                  -            -                   -
2  Never sent (queued)       queued       -                  -            -                   -
3  Sent, no reply            submitted    -                  awaiting     -                   -
4  Sent, no reply            submitted    -                  awaiting     -                   -
5  Sent, no reply            submitted    -                  awaiting     -                   -
6  Acknowledged only         submitted    -                  acknowledged acknowledgement     mail
7  Acknowledged only         submitted    -                  acknowledged -                   owner
8  Rejected (no interview)   submitted    -                  rejected     rejection           mail
9  Rejected (post-interview) submitted    -                  rejected     interview,rejection mail
10 Interview pending         submitted    -                  interview    -                   owner
11 Offer                     submitted    -                  offer        offer               mail
12 Closed by owner           failed       rejected_at_review -            -                   -

Hand-worked expected numbers for the 12 applications:

  Metric                              Expected  Applications included
  ----------------------------------- --------- -----------------------------------------------
  total                               12        #1..#12
  submitted (sent)                    9         #3..#11
  never sent                          2         #1 (needs_review), #2 (queued)
  closed by owner (failed)            1         #12 (failed / rejected_at_review)
  needs_review (waiting on owner)     1         #1
  in_progress                         1         #2
  answered / replied (heard back)     4         #8, #9, #10, #11 (#6, #7 acknowledged only)
  engaged                             3         #9 (had interview), #10, #11
  interviews                          2         #9 (rejected after interview), #10
  offers                              1         #11
  rejected                            2         #8, #9
  answer_rate (response rate)         4 / 9     4 answered / 9 submitted
  engagement_rate                     3 / 9     3 engaged / 9 submitted
  answered from mail                  3         #8, #9, #11
  answered typed by owner             1         #10
  empty / 0 submitted rates           None      nothing to divide by, not 0.0
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.chat_applications import own_count_answer, read_own_count
from apps.api.routers import analytics as analytics_router
from packages.core.enums import (
    ApplicationStatus,
    Classification,
    EmailMode,
    FailureReason,
    Outcome,
)
from packages.core.models import (
    Application,
    Candidate,
    Company,
    InboundMessage,
    Posting,
    Profile,
    User,
)

EXPECTED = {
    "total": 12,
    "submitted": 9,
    "needs_review": 1,
    "failed": 1,
    "in_progress": 1,
    "answered": 4,
    "engaged": 3,
    "interviews": 2,
    "offers": 1,
    "rejected": 2,
    "answer_rate": 4 / 9,
    "engagement_rate": 3 / 9,
}


def _leading_count(answer: str) -> int:
    match = re.match(r"^([\d,]+)\s", answer)
    assert match is not None, f"Expected leading count in assistant answer: {answer!r}"
    return int(match.group(1).replace(",", ""))


async def _ask_assistant(session: AsyncSession, question: str) -> int:
    asked = read_own_count(question)
    assert asked is not None, f"Assistant did not parse own-count question: {question!r}"
    return _leading_count(await own_count_answer(session, asked))


async def _seed_owner(session: AsyncSession) -> tuple[Candidate, Profile, Company]:
    now = datetime.now(UTC)
    user = User(id=uuid4(), email=f"owner-{uuid4().hex[:8]}@example.com", created_at=now)
    candidate = Candidate(
        id=uuid4(),
        user_id=user.id,
        name="Test Owner",
        email=user.email,
        email_mode=EmailMode.MANAGED.value,
        created_at=now,
    )
    profile = Profile(
        id=uuid4(),
        candidate_id=candidate.id,
        label="Backend",
        links_json={},
        answers_kv_json={},
        min_match_score=0.0,
        auto_submit=False,
        created_at=now,
    )
    company = Company(
        id=uuid4(),
        name="Acme Corp",
        poll_interval_s=3600,
        source_status="verified",
        source_evidence={},
        created_at=now,
    )
    session.add(user)
    await session.flush()
    session.add(candidate)
    await session.flush()
    session.add_all([profile, company])
    await session.flush()
    return candidate, profile, company


async def _add_application(
    session: AsyncSession,
    *,
    candidate: Candidate,
    profile: Profile,
    company: Company,
    index: int,
    status: ApplicationStatus,
    outcome: Outcome | None = None,
    failure_reason: FailureReason | None = None,
    created_at: datetime,
    outcome_at: datetime | None = None,
    mail_events: list[tuple[Classification, datetime]] | None = None,
) -> Application:
    url = f"https://boards.greenhouse.io/acme/jobs/{index}-{uuid4().hex[:6]}"
    posting = Posting(
        id=uuid4(),
        company_id=company.id,
        ats_type="greenhouse",
        url=url,
        title=f"Software Engineer {index}",
        first_seen_at=created_at - timedelta(days=1),
        canonical_locked=False,
    )
    app = Application(
        id=uuid4(),
        candidate_id=candidate.id,
        profile_id=profile.id,
        posting_id=posting.id,
        url=url,
        ats="greenhouse",
        status=status.value,
        failure_reason=failure_reason.value if failure_reason else None,
        outcome=outcome.value if outcome else None,
        outcome_at=outcome_at,
        created_at=created_at,
        updated_at=outcome_at or created_at,
    )
    session.add(posting)
    await session.flush()
    session.add(app)
    await session.flush()
    for seq, (classification, at) in enumerate(mail_events or (), start=1):
        session.add(
            InboundMessage(
                id=uuid4(),
                candidate_id=candidate.id,
                application_id=app.id,
                message_id=f"msg-{index}-{seq}-{uuid4().hex[:6]}",
                from_addr="recruiting@acme.example",
                subject=f"{classification.value} for job {index}",
                body="Update on your application.",
                classification=classification.value,
                link_method="alias",
                at=at,
            )
        )
    return app


async def _seed_twelve_applications(session: AsyncSession) -> None:
    candidate, profile, company = await _seed_owner(session)
    base = datetime.now(UTC) - timedelta(days=10)
    specs = [
        # 2 never sent
        (1, ApplicationStatus.NEEDS_REVIEW, None, None, None, None),
        (2, ApplicationStatus.QUEUED, None, None, None, None),
        # 3 sent with no reply
        (3, ApplicationStatus.SUBMITTED, Outcome.AWAITING, None, None, None),
        (4, ApplicationStatus.SUBMITTED, Outcome.AWAITING, None, None, None),
        (5, ApplicationStatus.SUBMITTED, Outcome.AWAITING, None, None, None),
        # 2 acknowledged only (one from mail, one owner-typed)
        (
            6,
            ApplicationStatus.SUBMITTED,
            Outcome.ACKNOWLEDGED,
            None,
            base + timedelta(days=1),
            [(Classification.ACKNOWLEDGEMENT, base + timedelta(days=1))],
        ),
        (
            7,
            ApplicationStatus.SUBMITTED,
            Outcome.ACKNOWLEDGED,
            None,
            base + timedelta(days=1),
            None,
        ),
        # 2 rejected (one directly from mail, one after an interview from mail)
        (
            8,
            ApplicationStatus.SUBMITTED,
            Outcome.REJECTED,
            None,
            base + timedelta(days=3),
            [(Classification.REJECTION, base + timedelta(days=3))],
        ),
        (
            9,
            ApplicationStatus.SUBMITTED,
            Outcome.REJECTED,
            None,
            base + timedelta(days=5),
            [
                (Classification.INTERVIEW, base + timedelta(days=2)),
                (Classification.REJECTION, base + timedelta(days=5)),
            ],
        ),
        # 1 interview pending (owner-typed, no mail)
        (
            10,
            ApplicationStatus.SUBMITTED,
            Outcome.INTERVIEW,
            None,
            base + timedelta(days=4),
            None,
        ),
        # 1 offer (from mail)
        (
            11,
            ApplicationStatus.SUBMITTED,
            Outcome.OFFER,
            None,
            base + timedelta(days=6),
            [(Classification.OFFER, base + timedelta(days=6))],
        ),
        # 1 closed by owner
        (
            12,
            ApplicationStatus.FAILED,
            None,
            FailureReason.REJECTED_AT_REVIEW,
            None,
            None,
        ),
    ]
    for index, status, outcome, reason, outcome_at, mail in specs:
        await _add_application(
            session,
            candidate=candidate,
            profile=profile,
            company=company,
            index=index,
            status=status,
            outcome=outcome,
            failure_reason=reason,
            created_at=base,
            outcome_at=outcome_at,
            mail_events=mail,
        )
    await session.flush()


def _clear_conversion_cache() -> None:
    for cache in analytics_router._conversion_cache.values():
        cache._entry = None


@pytest.mark.asyncio
async def test_analytics_funnel_matches_hand_table(db_session: AsyncSession) -> None:
    await _seed_twelve_applications(db_session)
    body = (await analytics_router.read_funnel(db_session)).model_dump()
    assert body["total"] == EXPECTED["total"]
    assert body["submitted"] == EXPECTED["submitted"]
    assert body["needs_review"] == EXPECTED["needs_review"]
    assert body["failed"] == EXPECTED["failed"]
    assert body["answered"] == EXPECTED["answered"]
    assert body["engaged"] == EXPECTED["engaged"]
    assert body["answer_rate"] == pytest.approx(EXPECTED["answer_rate"])
    assert body["engagement_rate"] == pytest.approx(EXPECTED["engagement_rate"])


@pytest.mark.asyncio
async def test_analytics_conversion_matches_hand_table(db_session: AsyncSession) -> None:
    await _seed_twelve_applications(db_session)
    _clear_conversion_cache()
    rows = (await analytics_router.read_conversion(db_session, by="source")).model_dump()["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["key"] == "greenhouse"
    assert row["submitted"] == EXPECTED["submitted"]
    assert row["replied"] == EXPECTED["answered"]
    assert row["interviewing"] == EXPECTED["interviews"]
    assert row["offered"] == EXPECTED["offers"]
    assert row["rejected"] == EXPECTED["rejected"]


@pytest.mark.asyncio
async def test_assistant_counts_match_hand_table(db_session: AsyncSession) -> None:
    await _seed_twelve_applications(db_session)
    assert (
        await _ask_assistant(db_session, "How many applications do I have in total?")
        == (EXPECTED["total"])
    )
    assert (
        await _ask_assistant(db_session, "How many applications have I submitted?")
        == (EXPECTED["submitted"])
    )
    assert (
        await _ask_assistant(db_session, "How many of my applications are waiting on me?")
        == (EXPECTED["needs_review"])
    )
    assert (
        await _ask_assistant(db_session, "How many of my applications failed?")
        == (EXPECTED["failed"])
    )
    assert (
        await _ask_assistant(db_session, "How many of my applications are in progress?")
        == (EXPECTED["in_progress"])
    )
    assert (
        await _ask_assistant(db_session, "How many of my applications have offers?")
        == (EXPECTED["offers"])
    )
    assert (
        await _ask_assistant(db_session, "How many of my applications were rejected?")
        == (EXPECTED["rejected"])
    )


@pytest.mark.asyncio
async def test_assistant_replies_count_matches_hand_table(db_session: AsyncSession) -> None:
    await _seed_twelve_applications(db_session)
    got = await _ask_assistant(db_session, "How many of my applications have I heard back from?")
    assert got == EXPECTED["answered"]


@pytest.mark.asyncio
async def test_assistant_interview_count_includes_rejected_after_interview(
    db_session: AsyncSession,
) -> None:
    await _seed_twelve_applications(db_session)
    got = await _ask_assistant(db_session, "How many of my applications have interviews?")
    assert got == EXPECTED["interviews"]


@pytest.mark.asyncio
async def test_replies_are_counted_for_one_job_title(db_session: AsyncSession) -> None:
    """#9 was interviewed and then rejected, and is the only one with this title."""
    await _seed_twelve_applications(db_session)
    interviewed = (
        await db_session.scalars(
            select(Posting)
            .join(Application, Application.posting_id == Posting.id)
            .join(InboundMessage, InboundMessage.application_id == Application.id)
            .where(InboundMessage.classification == Classification.INTERVIEW.value)
        )
    ).one()
    interviewed.title = "Data Analyst"
    await db_session.flush()

    ask = "How many interviews did I get for {} jobs?"
    assert await _ask_assistant(db_session, ask.format("data analyst")) == 1
    assert await _ask_assistant(db_session, ask.format("data engineer")) == 0
    heard = "How many of my applications for data analyst jobs heard back?"
    assert await _ask_assistant(db_session, heard) == 1


@pytest.mark.asyncio
async def test_a_dated_question_places_each_reply_by_its_own_date(
    db_session: AsyncSession,
) -> None:
    """Interviewed 40 days ago and rejected today: only the rejection is this week's."""
    candidate, profile, company = await _seed_owner(db_session)
    now = datetime.now(UTC)
    interviewed = now - timedelta(days=40)
    await _add_application(
        db_session,
        candidate=candidate,
        profile=profile,
        company=company,
        index=1,
        status=ApplicationStatus.SUBMITTED,
        outcome=Outcome.REJECTED,
        created_at=now - timedelta(days=50),
        outcome_at=now,
        mail_events=[(Classification.INTERVIEW, interviewed), (Classification.REJECTION, now)],
    )
    await db_session.flush()

    ask = "How many of my applications {} in the last {} days?"
    assert await _ask_assistant(db_session, ask.format("got interviews", 7)) == 0
    assert await _ask_assistant(db_session, ask.format("got interviews", 60)) == 1
    assert await _ask_assistant(db_session, ask.format("were rejected", 7)) == 1
    assert await _ask_assistant(db_session, ask.format("got replies", 7)) == 1


@pytest.mark.asyncio
async def test_assistant_and_analytics_leave_out_a_reply_to_an_unsent_application(
    db_session: AsyncSession,
) -> None:
    candidate, profile, company = await _seed_owner(db_session)
    now = datetime.now(UTC)
    await _add_application(
        db_session,
        candidate=candidate,
        profile=profile,
        company=company,
        index=1,
        status=ApplicationStatus.FAILED,
        failure_reason=FailureReason.MANUAL_COMPLETION_REQUIRED,
        outcome=Outcome.INTERVIEW,
        created_at=now,
        outcome_at=now,
        mail_events=[(Classification.INTERVIEW, now)],
    )
    await db_session.flush()
    _clear_conversion_cache()

    assert (await analytics_router.read_funnel(db_session)).answered == 0
    assert (await analytics_router.read_conversion(db_session, by="source")).rows == []
    assert await _ask_assistant(db_session, "How many of my applications got replies?") == 0
    assert await _ask_assistant(db_session, "How many of my applications have interviews?") == 0


@pytest.mark.asyncio
async def test_rejection_after_interview_still_counts_as_interview(
    db_session: AsyncSession,
) -> None:
    await _seed_twelve_applications(db_session)
    _clear_conversion_cache()
    funnel_body = (await analytics_router.read_funnel(db_session)).model_dump()
    conversion_row = (await analytics_router.read_conversion(db_session, by="source")).model_dump()[
        "rows"
    ][0]
    assert funnel_body["engaged"] == EXPECTED["engaged"]
    assert conversion_row["interviewing"] == EXPECTED["interviews"]
    assert conversion_row["rejected"] == EXPECTED["rejected"]


@pytest.mark.asyncio
async def test_no_submitted_applications_reports_null_rates_not_zero(
    db_session: AsyncSession,
) -> None:
    candidate, profile, company = await _seed_owner(db_session)
    now = datetime.now(UTC)
    await _add_application(
        db_session,
        candidate=candidate,
        profile=profile,
        company=company,
        index=1,
        status=ApplicationStatus.NEEDS_REVIEW,
        created_at=now,
    )
    await _add_application(
        db_session,
        candidate=candidate,
        profile=profile,
        company=company,
        index=2,
        status=ApplicationStatus.QUEUED,
        created_at=now,
    )
    await _add_application(
        db_session,
        candidate=candidate,
        profile=profile,
        company=company,
        index=3,
        status=ApplicationStatus.FAILED,
        failure_reason=FailureReason.REJECTED_AT_REVIEW,
        created_at=now,
    )
    await db_session.flush()

    body = (await analytics_router.read_funnel(db_session)).model_dump()
    assert body["total"] == 3
    assert body["submitted"] == 0
    assert body["answer_rate"] is None
    assert body["engagement_rate"] is None


@pytest.mark.xfail(
    strict=True,
    reason="applications.outcome has no source column, and only the inbox writes it",
)
@pytest.mark.asyncio
async def test_mail_and_owner_typed_outcomes_are_told_apart(
    db_session: AsyncSession,
) -> None:
    await _seed_twelve_applications(db_session)
    _clear_conversion_cache()
    funnel_body = (await analytics_router.read_funnel(db_session)).model_dump()
    conversion_body = (await analytics_router.read_conversion(db_session, by="source")).model_dump()
    provenance_keys = {
        key
        for payload in (funnel_body, *conversion_body["rows"])
        for key in payload
        if any(word in key for word in ("mail", "manual", "owner", "origin", "provenance"))
    }
    assert provenance_keys, (
        "Analytics responses merge mail-read and owner-typed outcomes with no source breakdown"
    )
