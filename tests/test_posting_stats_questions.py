"""How a question becomes counts, by its parts, and what the reader leaves alone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from packages.matching.search_count import search_count
from packages.matching.stat_plan import QuestionKind
from packages.matching.stat_question import parse_stat_question
from packages.matching.stats_schema import GroupBy, Place, StatsRequest, WorkMode
from tests.test_posting_stats import posting

AI = ("machine_learning_engineer",)
DATA = ("data_engineer",)
ANALYST = ("data_analyst",)
SOFTWARE = ("software_engineer",)


def only(question: str, *earlier: str) -> StatsRequest:
    plan = parse_stat_question(question, earlier)
    assert plan is not None, question
    assert plan.kind is QuestionKind.COUNTS, (question, plan)
    assert len(plan.requests) == 1
    return plan.requests[0]


@pytest.mark.parametrize(
    ("questions", "request_"),
    [
        (
            (
                "how many data engineer jobs",
                "no. of data engineer roles",
                "any idea how many data engineer openings we're sitting on",
                "what does our supply of data engineer jobs look like",
                "size of the data engineer pool?",
                "do we have data engineer jobs",
                "how many data enginer jobs",
            ),
            StatsRequest(roles=DATA),
        ),
        (
            (
                "how many data engineer jobs that aren't remote",
                "how many on-site or hybrid data engineer jobs",
                "how many data engineer jobs excluding remote ones",
            ),
            StatsRequest(roles=DATA, work_mode=WorkMode.NOT_REMOTE),
        ),
        (
            (
                "how many senior data engineer jobs are remote",
                "remote data engineer jobs, senior level: how many",
            ),
            StatsRequest(roles=DATA, work_mode=WorkMode.REMOTE, ranks=("senior",)),
        ),
        (
            ("how many non-senior data engineer jobs", "how many data engineer jobs not senior"),
            StatsRequest(roles=DATA, without_ranks=("senior",)),
        ),
        (
            ("how many data engineer jobs at Acorn", "is Acorn hiring data engineers"),
            StatsRequest(roles=DATA, company="acorn"),
        ),
        (
            ("how many jobs except at Acorn", "count jobs not at Acorn"),
            StatsRequest(without_company="acorn"),
        ),
        (
            ("how many jobs outside California", "how many jobs not in California"),
            StatsRequest(without_place="california"),
        ),
        (("how many jobs in total", "how many jobs do we have"), StatsRequest()),
        (("how many jobs located in San Diego, CA",), StatsRequest(located="San Diego")),
        (("how many jobs outside my search area",), StatsRequest(place=Place.OUTSIDE)),
        (("how many jobs don't state a location",), StatsRequest(place=Place.UNSTATED)),
        (("how many jobs have manager in the title",), StatsRequest(title="manager")),
        (("how many jobs mention payroll in the description",), StatsRequest(mentions="payroll")),
        (("how many jobs were added since Monday",), StatsRequest(first_seen="since monday")),
        (("how many jobs went live last week",), StatsRequest(published="last week")),
        (("how many dental hygienist jobs",), StatsRequest(title="dental hygienist")),
        (
            ("how many data engineering manager jobs",),
            StatsRequest(title="data engineering manager"),
        ),
        (("how many AI engineer jobs need Kafka",), StatsRequest(roles=AI, skills=("kafka",))),
    ],
)
def test_the_parts_of_a_question_become_filters(questions, request_):
    for question in questions:
        assert only(question) == request_, question


def test_in_total_is_not_indiana_and_ok_is_not_oklahoma():
    for question in (
        "how many jobs in total",
        "ok how many jobs are in our db",
        "how many jobs or",
    ):
        assert only(question).located is None, question


@pytest.mark.parametrize(
    ("question", "kind", "requests"),
    [
        (
            "what is the ratio of AI engineer jobs to data engineer jobs",
            QuestionKind.RATIO,
            (StatsRequest(roles=AI), StatsRequest(roles=DATA)),
        ),
        (
            "are there more data engineer or data analyst jobs",
            QuestionKind.RATIO,
            (StatsRequest(roles=DATA), StatsRequest(roles=ANALYST)),
        ),
        (
            "what percent of AI engineer jobs are remote?",
            QuestionKind.SHARE,
            (StatsRequest(roles=AI, work_mode=WorkMode.REMOTE), StatsRequest(roles=AI)),
        ),
        (
            "out of all jobs what percent are data engineer",
            QuestionKind.SHARE,
            (StatsRequest(roles=DATA), StatsRequest()),
        ),
        (
            "how much of our database is data engineer jobs",
            QuestionKind.SHARE,
            (StatsRequest(roles=DATA), StatsRequest()),
        ),
        (
            "are most jobs remote",
            QuestionKind.SHARE,
            (StatsRequest(work_mode=WorkMode.REMOTE), StatsRequest()),
        ),
        (
            "how many AI engineer jobs are remote and how many are in California",
            QuestionKind.COUNTS,
            (
                StatsRequest(roles=AI, work_mode=WorkMode.REMOTE),
                StatsRequest(roles=AI, place=Place.CALIFORNIA),
            ),
        ),
    ],
)
def test_two_sided_questions(question, kind, requests):
    plan = parse_stat_question(question)
    assert plan is not None
    assert (plan.kind, plan.requests) == (kind, requests)


@pytest.mark.parametrize(
    ("question", "group", "roles"),
    [
        ("data engineer jobs per employer", GroupBy.COMPANY, DATA),
        ("break down data engineer jobs by company", GroupBy.COMPANY, DATA),
        ("how are data engineer jobs spread across companies", GroupBy.COMPANY, DATA),
        ("what companies have data engineer jobs", GroupBy.COMPANY, DATA),
        ("list companies by number of jobs", GroupBy.COMPANY, ()),
        ("jobs by role", GroupBy.ROLE, ()),
        ("which roles are most common", GroupBy.ROLE, ()),
        ("show the count of jobs for each title", GroupBy.TITLE, ()),
    ],
)
def test_breakdowns(question, group, roles):
    plan = parse_stat_question(question)
    assert plan is not None
    assert plan.kind is QuestionKind.GROUP
    assert (plan.requests[0].group_by, plan.requests[0].roles) == (group, roles)


def test_several_jobs_are_counted_together_and_apart():
    plan = parse_stat_question("how many data engineer and data analyst jobs")
    assert plan is not None
    assert plan.requests[0].any_titles == ("data engineer", "data analyst")
    assert [named.title for named in plan.either] == ["data engineer", "data analyst"]


def test_a_follow_up_keeps_what_came_before():
    first = "how many AI engineer jobs"
    remote = "how many of those are remote"
    assert only(remote, first) == StatsRequest(roles=AI, work_mode=WorkMode.REMOTE)
    assert only("what about data engineers", first, remote) == StatsRequest(
        roles=DATA, work_mode=WorkMode.REMOTE
    )
    assert only("and in California?", first) == StatsRequest(roles=AI, place=Place.CALIFORNIA)
    assert only("list them", first) == StatsRequest(roles=AI)
    grouped = parse_stat_question("which companies have them", (first,))
    assert grouped is not None
    assert grouped.requests[0].group_by is GroupBy.COMPANY


@pytest.mark.parametrize(
    ("question", "earlier", "unread"),
    [
        ("how many data engineer jobs offer visa sponsorship", (), "visa sponsorship"),
        ("how many data engineer jobs pay over 200k", (), "200k"),
        ("and hybrid?", ("how many remote jobs",), "hybrid"),
        ("total for both", ("how many jobs at Acorn", "and at Stripe?"), "both"),
    ],
)
def test_a_filter_it_cannot_read_stops_the_count(question, earlier, unread):
    """A number without the filter would answer a different question."""
    plan = parse_stat_question(question, earlier)
    assert plan is not None
    assert plan.kind is QuestionKind.UNREAD
    assert unread in " ".join(plan.unread)


@pytest.mark.parametrize(
    "question",
    [
        "what percent of my applications got interviews",
        "show me jobs at On Me",
        "and remote?",
        "what skills am I missing",
        "how many years of experience do AI engineer jobs ask for",
        "which of these jobs suits me best",
        "how many jobs should I apply to",
    ],
)
def test_other_questions_are_left_to_the_chat(question):
    assert parse_stat_question(question) is None


def test_a_benefit_is_counted_by_the_search():
    assert (
        search_count("do you know how many jobs have a pension") == "how many jobs have a pension"
    )
    assert search_count("how many data engineer jobs") is None


def test_these_without_a_question_before_asks_which():
    plan = parse_stat_question("how many of those are remote")
    assert plan is not None
    assert plan.kind is QuestionKind.UNCLEAR


@pytest.mark.parametrize(
    ("question", "kind", "window"),
    [
        ("how many new jobs this week", "counts", "this week"),
        ("new AI engineer jobs today", "counts", "today"),
        ("AI engineer jobs in the last 3 days", "counts", "3 days"),
        ("average salary of AI engineer jobs", "salary", None),
        ("highest paying AI engineer jobs", "top paid", None),
        ("what skills do AI engineer jobs ask for", "skills", None),
    ],
)
def test_dates_pay_and_skills(question, kind, window):
    plan = parse_stat_question(question)
    assert plan is not None
    assert plan.kind == kind
    assert plan.requests[0].first_seen == window


@pytest.mark.parametrize(
    ("question", "own"),
    [
        ("how many jobs did I apply to", True),
        ("How many roles have I applied for so far?", True),
        ("how many applications do I have waiting", True),
        ("how many jobs should I apply to", False),
        ("how many jobs did Stripe post", False),
    ],
)
def test_jobs_the_owner_applied_to_are_not_every_open_job(question, own):
    from packages.matching.retrieve import asks_about_own_applications

    assert asks_about_own_applications(question) is own


def test_an_abbreviated_title_counts_with_the_title_it_stands_for():
    from types import SimpleNamespace

    from apps.api.chat_facts import _asked_kind

    kinds = (("AI engineer", 5), ("machine learning engineer", 3), ("ML engineer", 2))
    found = SimpleNamespace(kinds=kinds)
    asked = _asked_kind("how many ML engineer jobs are there", found)
    assert asked == ("machine learning engineer", 5)
    assert _asked_kind("how many AI engineer jobs", found) == ("AI engineer", 5)


async def test_question_prefixes_are_not_employer_names():
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from packages.matching import idf
    from packages.matching.embed import tokenize
    from packages.matching.retrieve import _named_companies

    registry = [(uuid4(), name) for name in ("Percent", "On Me", "Show Me")]
    session = Mock()
    session.execute = AsyncMock(return_value=Mock(all=Mock(return_value=registry)))
    frequencies = idf.DocumentFrequencies(total=200, counts={"percent": 1, "show": 1, "me": 1})
    for question in ("What percent of AI engineer jobs are remote?", "Show me AI engineer jobs"):
        result = await _named_companies(session, set(tokenize(question)), frequencies, question)
        assert result == ([], set(), [], [])


async def answer(session, question, *earlier):
    from apps.api.chat_stats import answer_stat_question

    plan = parse_stat_question(question, earlier)
    assert plan is not None
    return (await answer_stat_question(session, plan)).text


async def test_the_reply_leads_with_the_number_asked_for(db_session):
    for title, place in (
        ("AI Engineer", "Remote, US"),
        ("AI Engineer", "Oakland, CA"),
        ("Machine Learning Engineer", "San Jose, CA"),
        ("Data Engineer", "San Diego, CA"),
    ):
        await posting(db_session, title, place)

    share = await answer(db_session, "what percent of AI engineer jobs are remote")
    assert share.startswith("50%")
    ratio = await answer(db_session, "ratio of AI engineer jobs to data engineer jobs")
    assert "2 to 1" in ratio and "3 to 1" in ratio
    assert "outside" not in await answer(db_session, "how many jobs in California")


async def test_a_date_window_counts_its_own_days(db_session):
    old = await posting(db_session, "Data Engineer", "San Diego, CA")
    old.first_seen_at = datetime.now(UTC) - timedelta(days=40)
    await posting(db_session, "Data Engineer", "San Diego, CA")
    await db_session.flush()
    assert (await answer(db_session, "data engineer jobs in the last 3 days")).startswith("1 ")
    assert (await answer(db_session, "how many data engineer jobs")).startswith("2 ")


async def test_market_pay_is_answered_and_the_owners_is_refused(client):
    market = (await client.post("/chat", json={"message": "average salary of AI jobs"})).json()
    owner = (await client.post("/chat", json={"message": "What is my salary?"})).json()
    assert market["provider"] == "facts"
    assert owner["provider"] == "refused"
