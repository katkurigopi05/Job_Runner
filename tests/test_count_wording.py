"""Wordings the counting rules had read as something else."""

from __future__ import annotations

import pytest

from apps.api.chat_applications import Counted, OwnCount, own_count_answer, read_own_count
from apps.api.chat_stats import stat_reply
from packages.core.enums import ApplicationStatus
from packages.core.models import Application, Candidate, Company, Posting, Profile, User
from packages.matching.question_form import leans_back
from packages.matching.stat_question import QuestionKind, parse_stat_question


def said(question: str) -> list[dict[str, object]]:
    """Every limit the rules read, one entry for each count."""
    read = parse_stat_question(question)
    assert read is not None
    kept = ("title", "any_titles", "company", "work_mode", "located", "cities", "ranks")
    return [
        {
            field: getattr(request, field)
            for field in (*kept, "without_titles")
            if getattr(request, field) not in (None, (), "any")
        }
        for request in read.requests
    ]


@pytest.mark.parametrize(
    "question",
    [
        "How many jobs at Acorn versus jobs at Birch?",
        "How many jobs at Acorn and jobs at Birch?",
        "How many jobs at Acorn vs Birch?",
        "How many jobs at Acorn compared with how many at Birch?",
    ],
)
def test_two_employers_are_never_one_name(question):
    assert said(question) == [{"company": "acorn"}, {"company": "birch"}]


def test_a_second_employer_is_not_read_as_a_job():
    asked = "How many jobs at Procter and Gamble and what about Unilever?"
    assert said(asked) == [{"company": "procter and gamble"}, {"company": "unilever"}]


def test_two_employers_added_up_are_not_one_name():
    read = parse_stat_question("How many jobs at Acorn and Birch together?")
    assert read is None or not read.requests


def test_an_employer_called_together_keeps_its_name():
    read = parse_stat_question("How many jobs at Together AI versus Anthropic?")
    assert [request.company for request in read.requests] == ["together ai", "anthropic"]
    assert not read.is_summed


def test_each_job_keeps_what_is_left_out_of_it():
    asked = "How many nurse jobs excluding managers or driver jobs excluding supervisors?"
    assert [one["without_titles"] for one in said(asked)] == [("manager",), ("supervisor",)]


def test_an_employer_with_and_in_its_name_stays_one():
    assert said("How many jobs at Smith and Jones?") == [{"company": "smith and jones"}]


@pytest.mark.parametrize(
    ("question", "counts"),
    [
        ("How many jobs, and can you tell me how many are remote?", [{}, {"work_mode": "remote"}]),
        (
            "How many accountant jobs and what about designer jobs?",
            [{"title": "accountant"}, {"title": "designer"}],
        ),
        (
            "How many jobs in Denver and what about Chicago?",
            [{"located": "Denver"}, {"located": "Chicago"}],
        ),
        (
            "Which has more senior jobs, accountants or welders? Give me both numbers.",
            [
                {"title": "accountant", "ranks": ("senior",)},
                {"title": "welder", "ranks": ("senior",)},
            ],
        ),
    ],
)
def test_two_counts_are_both_given(question, counts):
    assert said(question) == counts


@pytest.mark.parametrize(
    ("question", "limits"),
    [
        (
            "How many remote nurse jobs and remote driver jobs?",
            {"any_titles": ("nurse", "driver"), "work_mode": "remote"},
        ),
        (
            "How many senior nurse and senior driver jobs are there altogether?",
            {"any_titles": ("nurse", "driver"), "ranks": ("senior",)},
        ),
        (
            "How many engineers, not counting DevOps or platform?",
            {"title": "engineer", "without_titles": ("devops", "platform")},
        ),
        ("How many accountant jobs could I go for?", {"title": "accountant"}),
        ("The number of accountant jobs I could go for today", {"title": "accountant"}),
        ("How many jobs in Oakland or San Jose?", {"cities": ("oakland", "san jose")}),
        ("The size of the list, not the list itself: accountant jobs", {"title": "accountant"}),
        (
            "How many accountant jobs are there, or are there only a handful?",
            {"title": "accountant"},
        ),
    ],
)
def test_one_count_holds_every_limit(question, limits):
    assert said(question) == [limits]


def test_not_just_my_area_is_everywhere():
    read = parse_stat_question("Count the welder jobs in the database, not just my area.")
    assert read.requests[0].place == "everywhere"


@pytest.mark.parametrize(
    "question",
    [
        "How many jobs did you show me yesterday?",
        "How many jobs are in Berkeley and in Palo Alto at the same time?",
        "How many jobs at Marks and Spencer versus Tesco jobs in London?",
        "How many nurses or drivers, excluding on-site jobs?",
        "How many jobs are in Seattle or Portland?",
    ],
)
def test_what_is_not_kept_is_not_counted(question):
    read = parse_stat_question(question)
    assert read.kind is QuestionKind.UNREAD and not read.requests


def test_an_it_that_stands_for_nothing_does_not_reach_back():
    assert not leans_back("Is it worth checking for accountant jobs? What's the actual number?")
    assert leans_back("How many of those are remote?")


async def _company(db_session, name: str, titles: list[str]) -> list[Posting]:
    company = Company(name=name)
    db_session.add(company)
    await db_session.flush()
    jobs = [
        Posting(
            company_id=company.id,
            title=title,
            location="Oakland, CA",
            url=f"https://{name}.test/{at}",
        )
        for at, title in enumerate(titles)
    ]
    db_session.add_all(jobs)
    await db_session.flush()
    return jobs


async def test_two_employers_together_lead_with_the_sum(db_session):
    await _company(db_session, "Acorn", ["Welder", "Painter"])
    await _company(db_session, "Birch", ["Welder"])
    asked = "How many jobs at Acorn and jobs at Birch combined?"
    reply = await stat_reply(db_session, parse_stat_question(asked))
    assert reply.reply.startswith("3 open jobs between them.\n2 Acorn jobs and 1 Birch job")
    asked = "How many closed jobs at Acorn versus closed jobs at Birch combined?"
    reply = await stat_reply(db_session, parse_stat_question(asked))
    assert reply.reply.startswith("0 closed jobs between them.")


@pytest.mark.parametrize(
    ("question", "read"),
    [
        ("How many of my applications haven't been sent yet?", OwnCount(Counted.NOT_SENT)),
        (
            "How many data analyst jobs have I applied to?",
            OwnCount(Counted.SUBMITTED, title="data analyst"),
        ),
        (
            "How many of my applications went wrong and didn't go through?",
            OwnCount(Counted.FAILED),
        ),
        ("How many nurse and driver jobs have I applied to?", None),
        ("How many remote jobs have I applied to?", None),
        ("How many of my applications for Needs Assessment Specialist jobs did I send?", None),
        ("How many of my applications were sent to the hiring manager?", None),
        ("How many applications did I send to Acorn?", None),
    ],
)
def test_own_applications_are_read_with_their_limits(question, read):
    assert read_own_count(question) == read


async def test_own_applications_are_counted_by_job_and_by_not_sent(db_session):
    analyst, senior, painter = await _company(
        db_session, "Acorn", ["Data Analyst", "Senior Data Analyst", "Painter"]
    )
    user = User(email="person@example.test")
    db_session.add(user)
    await db_session.flush()
    owner = Candidate(user_id=user.id, name="Test Person", email="person@example.test")
    db_session.add(owner)
    await db_session.flush()
    profile = Profile(candidate_id=owner.id, label="default")
    db_session.add(profile)
    await db_session.flush()
    whose = {"candidate_id": owner.id, "profile_id": profile.id}
    sent, waiting = ApplicationStatus.SUBMITTED, ApplicationStatus.NEEDS_REVIEW
    for job, status in ((analyst, sent), (senior, waiting), (painter, sent)):
        db_session.add(Application(**whose, posting_id=job.id, url=job.url, status=status))
    db_session.add(Application(**whose, url="https://x.example.test/1", status=sent))
    await db_session.flush()

    by_job = await own_count_answer(db_session, OwnCount(Counted.SUBMITTED, title="data analyst"))
    unsent = await own_count_answer(db_session, OwnCount(Counted.NOT_SENT))

    assert by_job.startswith("1 application for jobs with “data analyst” in the title submitted.")
    assert "1 more are for a job whose title is not stored." in by_job
    assert unsent.startswith("1 application not sent.")
