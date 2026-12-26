"""Outcome-focused tests for inbound routing, classification, calendar, and OTP safety."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import structlog.testing
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.enums import ApplicationStatus, Classification
from packages.core.models import Application, Candidate, Company, Posting, Profile, User
from packages.core.models_tracking import ApplicationTask
from packages.inbox.classify import LLMClassifier, RuleClassifier, classify_message
from packages.inbox.route import InboundEmail, route_message
from packages.tracking.ics import render
from packages.tracking.reminders import Reminder, ring_due

NY = ZoneInfo("America/New_York")
LA = ZoneInfo("America/Los_Angeles")


async def _seed_application(
    session: AsyncSession,
    *,
    company_name: str = "Cedarbrook Analytics",
    domain: str = "cedarbrook.example",
    title: str = "Systems Analyst",
    status: ApplicationStatus = ApplicationStatus.SUBMITTED,
    outcome: str = "awaiting",
) -> Application:
    user = User(email="maren.lindholm@example.test")
    session.add(user)
    await session.flush()

    candidate = Candidate(
        user_id=user.id,
        name="Maren Lindholm",
        email="maren.lindholm@example.test",
    )
    session.add(candidate)
    await session.flush()

    profile = Profile(candidate_id=candidate.id, label="default")
    session.add(profile)
    await session.flush()

    company = Company(name=company_name, domain=domain)
    session.add(company)
    await session.flush()

    posting = Posting(
        company_id=company.id,
        url=f"https://jobs.{domain}/roles/402",
        title=title,
    )
    session.add(posting)
    await session.flush()

    application = Application(
        candidate_id=candidate.id,
        profile_id=profile.id,
        posting_id=posting.id,
        url=posting.url,
        status=status.value,
        outcome=outcome,
    )
    session.add(application)
    await session.flush()
    return application


def _alias_for(application: Application) -> str:
    return f"maren+app{application.id.hex}@example.test"


async def test_rejection_mentioning_interview_and_interview_mentioning_unfortunately() -> None:
    """Case 3: mixed-cue wording gets the right label or abstains for the owner."""
    rejection = await classify_message(
        "Update on your Cedarbrook Analytics interview",
        (
            "Hi Maren,\n\n"
            "Thank you for taking the time to interview with Cedarbrook Analytics. "
            "After careful consideration, we have decided not to move forward with "
            "your application for the Systems Analyst role."
        ),
    )
    assert rejection.classification in (Classification.REJECTION, Classification.NOISE)
    assert rejection.classification is Classification.REJECTION

    invitation = await classify_message(
        "Interview invitation — Kestrel Robotics",
        (
            "Hi Maren,\n\n"
            "We would love to schedule an interview with our platform team next week. "
            "Unfortunately the office is closed Monday, so please share your availability "
            "for Tuesday or Wednesday."
        ),
    )
    assert invitation.classification in (Classification.INTERVIEW, Classification.NOISE)
    assert invitation.classification is Classification.INTERVIEW


async def test_late_acknowledgement_does_not_overwrite_offer(
    db_session: AsyncSession,
) -> None:
    """Case 4: an offer stays when a late automatic acknowledgement arrives."""
    application = await _seed_application(
        db_session,
        company_name="Vespera Systems",
        domain="vespera.example",
        title="Backend Engineer",
    )
    alias = _alias_for(application)

    offer_result = await route_message(
        db_session,
        InboundEmail(
            message_id="<offer-vespera-1@vespera.example>",
            from_addr="devon.okafor@vespera.example",
            to_addr=alias,
            subject="Formal offer from Vespera Systems",
            body="Hi Maren, we are pleased to offer you the Backend Engineer position.",
        ),
    )
    assert offer_result.outcome_set == "offer"
    assert application.outcome == "offer"

    ack_result = await route_message(
        db_session,
        InboundEmail(
            message_id="<ack-vespera-late@vespera.example>",
            from_addr="noreply@vespera.example",
            to_addr=alias,
            subject="We received your application",
            body="Thank you for applying to Vespera Systems. We received your application.",
        ),
    )
    assert ack_result.outcome_set is None
    assert application.outcome == "offer"


@pytest.mark.parametrize(
    ("ny_dt", "expected_utc_stamp", "expected_la_offset_hours"),
    [
        # Before the 2026-03-08 US DST change (EST -05:00 -> PST -08:00).
        (datetime(2026, 3, 6, 9, 0, tzinfo=NY), "20260306T140000Z", -8),
        # After the 2026-03-08 US DST change (EDT -04:00 -> PDT -07:00).
        (datetime(2026, 3, 10, 9, 0, tzinfo=NY), "20260310T130000Z", -7),
    ],
)
async def test_ny_nine_am_invitation_is_six_am_la_in_ics_and_reminder(
    worker_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    ny_dt: datetime,
    expected_utc_stamp: str,
    expected_la_offset_hours: int,
) -> None:
    """Case 5: 9:00 New York is 6:00 Los Angeles in both .ics and reminder across March DST."""
    application = await _seed_application(
        worker_session,
        company_name="Alder & Pine Logistics",
        domain="alderpine.example",
        title="Data Engineer",
    )
    task = ApplicationTask(
        application_id=application.id,
        kind="interview",
        title="Technical interview — Alder & Pine Logistics",
        due_at=ny_dt,
        reminder_at=ny_dt,
    )
    worker_session.add(task)
    await worker_session.commit()

    ics_text = render([(task, application.url)], now=ny_dt)
    match = re.search(r"DTSTART:(\d{8}T\d{6}Z)", ics_text)
    assert match is not None
    assert match.group(1) == expected_utc_stamp

    ics_la = (
        datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ")
        .replace(tzinfo=ZoneInfo("UTC"))
        .astimezone(LA)
    )
    assert (ics_la.year, ics_la.month, ics_la.day, ics_la.hour, ics_la.minute) == (
        ny_dt.year,
        ny_dt.month,
        ny_dt.day,
        6,
        0,
    )
    assert ics_la.utcoffset().total_seconds() == expected_la_offset_hours * 3600

    sent: list[Reminder] = []

    async def _fake_send(reminder: Reminder) -> list[str]:
        sent.append(reminder)
        return ["log"]

    monkeypatch.setattr("packages.tracking.reminders._send", _fake_send)

    before_la = datetime(ny_dt.year, ny_dt.month, ny_dt.day, 5, 59, tzinfo=LA)
    assert await ring_due(worker_session, now=before_la) == 0
    assert sent == []

    at_la = datetime(ny_dt.year, ny_dt.month, ny_dt.day, 6, 0, tzinfo=LA)
    assert await ring_due(worker_session, now=at_la) == 1
    assert len(sent) == 1
    assert sent[0].due_at is not None
    reminded_la = datetime.fromisoformat(sent[0].due_at).astimezone(LA)
    assert (
        reminded_la.year,
        reminded_la.month,
        reminded_la.day,
        reminded_la.hour,
        reminded_la.minute,
    ) == (ny_dt.year, ny_dt.month, ny_dt.day, 6, 0)


async def test_verification_code_never_appears_in_logs_or_model_prompt(
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Case 6: a verification code appears in no log line and in no text given to a model."""
    application = await _seed_application(
        db_session,
        company_name="Kestrel Robotics",
        domain="kestrel.example",
        title="Platform Engineer",
        status=ApplicationStatus.NEEDS_OTP,
    )
    alias = _alias_for(application)

    seen_by_model: list[str] = []

    class _RecordingProvider:
        async def complete(self, system: str, prompt: str, **kwargs: object) -> str:
            seen_by_model.append(system)
            seen_by_model.append(prompt)
            return "otp"

    provider = _RecordingProvider()
    routed_code = "847291"
    fallback_code = "936184"

    caplog.set_level(logging.DEBUG)
    with structlog.testing.capture_logs() as struct_logs:
        result = await route_message(
            db_session,
            InboundEmail(
                message_id="<otp-kestrel-1@kestrel.example>",
                from_addr="security@kestrel.example",
                to_addr=alias,
                subject=f"Your verification code is {routed_code}",
                body=f"Hi Devon, enter verification code {routed_code} to continue.",
            ),
            provider=provider,
        )
        assert result.classification is Classification.OTP
        assert result.status_changed is True

        # Also exercise the model-fallback path directly to prove codes are scrubbed
        # even when an email reaches the model.
        await LLMClassifier(provider).classify(
            f"Kestrel notice {fallback_code}",
            f"Hi Devon, {fallback_code} is ready for your account.",
        )

    assert len(seen_by_model) >= 2
    model_text = "\n".join(seen_by_model)
    assert routed_code not in model_text
    assert fallback_code not in model_text

    all_logs = caplog.text + "\n" + "\n".join(str(entry) for entry in struct_logs)
    assert routed_code not in all_logs
    assert fallback_code not in all_logs


@pytest.mark.parametrize(
    "body",
    [
        "Unfortunately, we cannot invite you to interview at this time.",
        "Thank you for taking the online assessment. Unfortunately, your score was below the bar.",
        "Unfortunately this role is no longer available. We would like to schedule time to talk.",
        "We enjoyed meeting you at the interview. Unfortunately we went a different way.",
        "Unfortunately the office could not offer you the position.",
    ],
)
def test_a_rejection_that_mentions_good_news_is_still_a_rejection(body: str) -> None:
    read = RuleClassifier().classify("Your application at Kestrel Robotics", body)
    assert read.classification is Classification.REJECTION


@pytest.mark.parametrize(
    ("body", "label"),
    [
        ("We invite you to an interview. Unfortunately the office is closed Monday.", "interview"),
        ("Please schedule your interview. Unfortunately, parking is limited.", "interview"),
        ("Unfortunately your interviewer is ill. Can we reschedule your interview?", "interview"),
        ("We are pleased to offer you the job. Unfortunately our portal is down.", "offer"),
    ],
)
def test_bad_news_about_something_practical_is_not_a_rejection(body: str, label: str) -> None:
    read = RuleClassifier().classify("Your application at Kestrel Robotics", body)
    assert read.classification.value == label


@pytest.mark.parametrize("code", ["847291", "847 291", "847-291", "7F3K9Q"])
async def test_no_shape_of_code_reaches_a_model(code: str) -> None:
    seen: list[str] = []

    class _Recording:
        async def complete(self, system: str, prompt: str, **kwargs: object) -> str:
            seen.append(prompt)
            return "other"

    await LLMClassifier(_Recording()).classify(f"Kestrel notice {code}", f"{code} is ready.")
    assert seen and code not in seen[0]


def test_an_invitation_that_is_withheld_is_not_an_interview() -> None:
    read = RuleClassifier().classify("Kestrel Robotics", "We cannot invite you to an interview.")
    assert read.classification is not Classification.INTERVIEW
