from __future__ import annotations

import pytest

from packages.matching.roles import ROLE_ALIASES
from packages.matching.stat_question import QuestionKind, parse_stat_question
from packages.matching.stats_schema import GroupBy, Place, StatMetric, StatsRequest, WorkMode

AI = ("machine_learning_engineer",)
DATA = ("data_engineer",)
REMOTE = WorkMode.REMOTE
ONSITE = WorkMode.NOT_REMOTE


@pytest.mark.parametrize(
    ("question", "previous", "kind", "requests"),
    [
        (
            "what is the ratio of AI engineer jobs to data engineer jobs",
            None,
            QuestionKind.RATIO,
            (StatsRequest(share_roles=AI), StatsRequest(share_roles=DATA)),
        ),
        (
            "ratio of remote to onsite jobs",
            None,
            QuestionKind.RATIO,
            (StatsRequest(share_work_mode=REMOTE), StatsRequest(share_work_mode=ONSITE)),
        ),
        (
            "show me the ratio of AI engineer jobs in our db",
            None,
            QuestionKind.SHARE,
            (StatsRequest(share_roles=AI),),
        ),
        (
            "what percent of AI engineer jobs are remote?",
            None,
            QuestionKind.SHARE,
            (StatsRequest(roles=AI, share_work_mode=REMOTE),),
        ),
        (
            "compare AI engineer and data engineer jobs",
            None,
            QuestionKind.COMPARE,
            tuple(
                request
                for role in (AI, DATA)
                for request in (
                    StatsRequest(
                        roles=role, share_work_mode=REMOTE, group_by=GroupBy.COMPANY, top=3
                    ),
                    StatsRequest(roles=role, place=Place.CALIFORNIA),
                )
            ),
        ),
        (
            "which companies have the most AI engineer jobs",
            None,
            QuestionKind.MOST,
            (StatsRequest(roles=AI, group_by=GroupBy.COMPANY, top=10),),
        ),
        (
            "how many jobs at each company",
            None,
            QuestionKind.GROUP,
            (StatsRequest(group_by=GroupBy.COMPANY, top=4),),
        ),
        (
            "jobs by role",
            None,
            QuestionKind.GROUP,
            (StatsRequest(group_by=GroupBy.ROLE, top=len(ROLE_ALIASES)),),
        ),
        (
            "how many AI engineer jobs are remote and how many are in California",
            None,
            QuestionKind.COUNTS,
            (
                StatsRequest(roles=AI, work_mode=REMOTE),
                StatsRequest(roles=AI, place=Place.CALIFORNIA),
            ),
        ),
        ("number of ML engineer jobs", None, QuestionKind.COUNTS, (StatsRequest(roles=AI),)),
        ("AI engineer jobs count", None, QuestionKind.COUNTS, (StatsRequest(roles=AI),)),
        (
            "how many of them are senior",
            "number of ML engineer jobs",
            QuestionKind.COUNTS,
            (StatsRequest(roles=AI, level="senior"),),
        ),
        (
            "how many of them are senior",
            "how many posting on AI Engineer",
            QuestionKind.COUNTS,
            (StatsRequest(roles=AI, level="senior"),),
        ),
        (
            "how many are in California",
            "how many AI engineer jobs are there",
            QuestionKind.COUNTS,
            (StatsRequest(roles=AI, place=Place.CALIFORNIA),),
        ),
        ("how many jobs are in our data base", None, QuestionKind.COUNTS, (StatsRequest(),)),
        (
            "highest paying data engineer jobs",
            None,
            QuestionKind.TOP_PAID,
            (StatsRequest(roles=DATA, metric=StatMetric.SALARY),),
        ),
        (
            "top skills for data engineer",
            None,
            QuestionKind.SKILLS,
            (StatsRequest(roles=DATA, metric=StatMetric.SKILLS),),
        ),
        (
            "and remote?",
            "which companies have the most AI engineer jobs",
            QuestionKind.COUNTS,
            (StatsRequest(roles=AI, work_mode=REMOTE),),
        ),
        (
            "what about data engineer",
            "show me the ratio of AI engineer jobs in our db",
            QuestionKind.SHARE,
            (StatsRequest(share_roles=DATA),),
        ),
        (
            "what about data engineer",
            "how many AI engineer jobs are remote",
            QuestionKind.COUNTS,
            (StatsRequest(roles=DATA, work_mode=REMOTE),),
        ),
    ],
)
def test_question_plans(question, previous, kind, requests):
    plan = parse_stat_question(question, previous)
    assert plan is not None
    assert plan.kind == kind
    assert plan.requests == requests


@pytest.mark.parametrize(
    "question",
    [
        "what percent of my applications got interviews",
        "how many AI engineer jobs need Kafka",
        "how many AI engineer jobs are not senior",
        "how many data engineering manager jobs",
        "how many jobs at Percent",
        "show me jobs at On Me",
        "compare AI engineer and data engineer jobs that use Python",
        "and remote?",
        "how many are in California",
        "what skills am I missing",
    ],
)
def test_unknown_subjects_and_qualifiers_are_left_to_chat(question):
    assert parse_stat_question(question) is None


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


async def test_prepare_answers_from_the_previous_question_without_retrieval(monkeypatch):
    from apps.api import chat_stats
    from apps.api.routers import chat
    from packages.core.schemas import ChatReply, ChatRequest, ChatTurn
    from packages.matching.stats_schema import PostingStats

    async def stats(session, requests):
        assert requests == (StatsRequest(roles=AI, level="senior"),)
        return (
            PostingStats(total=3, scope="senior AI / ML engineer postings in your search area"),
        )

    async def unexpected(*args, **kwargs):
        pytest.fail("The answer should come from posting statistics")

    monkeypatch.setattr(chat_stats, "posting_stats_many", stats)
    monkeypatch.setattr(chat, "retrieve", unexpected)
    monkeypatch.setattr(chat, "graph_intent", unexpected)
    result = await chat.prepare(
        ChatRequest(
            message="how many of them are senior",
            history=[
                ChatTurn(question="number of ML engineer jobs", answer="42 Data Engineer jobs")
            ],
        ),
        None,
    )
    assert isinstance(result, ChatReply)
    assert result.provider == "facts"
    assert result.reply.startswith("3 senior AI / ML engineer")
    assert "search area" in result.reply


@pytest.mark.parametrize(
    ("question", "rows", "expected"),
    [
        (
            "what is the ratio of AI engineer jobs to data engineer jobs",
            [(10, 3, 30), (10, 2, 20)],
            ("There are about 1.5 AI / ML engineer jobs for every data engineer job (3 to 2).",),
        ),
        (
            "ratio of remote to onsite jobs",
            [(49224, 15779, 32.06), (49224, 33445, 67.94)],
            ("about 2.1 on-site or hybrid jobs for every remote job (33,445 to 15,779)",),
        ),
        (
            "ratio of remote to onsite jobs",
            [(2, 2, 100), (2, 0, 0)],
            ("There are 2 remote jobs and 0 on-site or hybrid jobs.",),
        ),
        (
            "show me the ratio of AI engineer jobs in our db",
            [(10, 3, 30)],
            ("30% of the jobs in your search area are AI / ML engineer jobs (3 of 10).",),
        ),
        (
            "how many AI engineer jobs are remote and how many are in California",
            [(3, None, None), (2, None, None)],
            ("3 remote AI / ML engineer", "2 AI / ML engineer", "an office in California"),
        ),
        (
            "compare AI engineer and data engineer jobs",
            [(3, 1, 33.33), (2, None, None), (2, 1, 50), (1, None, None)],
            ("5 jobs", "| AI / ML engineer | 3 | 1 | 2 |", "Example Co (1)"),
        ),
        (
            "which companies have the most AI engineer jobs",
            [(3, None, None)],
            ("Example Co has the most AI / ML engineer jobs: 1.",),
        ),
    ],
)
async def test_stats_replies_lead_with_the_answer_and_include_scope(
    monkeypatch, question, rows, expected
):
    from apps.api import chat_stats
    from packages.matching.stats_schema import PostingStats, StatsGroup

    async def stats(session, requests):
        return tuple(
            PostingStats(
                scope="",
                total=total,
                matching=matching,
                percentage=percentage,
                groups=(StatsGroup(label="Example Co", count=1, percentage=None),),
            )
            for total, matching, percentage in rows
        )

    monkeypatch.setattr(chat_stats, "posting_stats_many", stats)
    plan = parse_stat_question(question)
    assert plan is not None
    reply = await chat_stats.answer_stat_question(None, plan)
    assert "\n\n" not in reply
    assert all(fragment in reply for fragment in expected)
    lines = [line for line in reply.splitlines() if line]
    assert 2 <= len(lines) <= 7
    assert lines[-1] == "Counted in your search area: California, or remote in the US."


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


async def test_stats_and_retrieval_use_the_same_structured_area_metadata():
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from packages.matching.posting_stats import posting_stats
    from packages.matching.retrieve import _open_area_total

    office = [{"raw": "San Jose", "country_code": "US", "state_code": "CA"}]
    metadata = [
        ("Denver, CO", "US", "CO", True, None),
        ("Austin, TX", "US", "TX", False, None),
        (None, "US", "CA", None, None),
        ("Austin, TX", None, None, None, office),
    ]
    session = Mock()
    session.execute = AsyncMock(
        side_effect=[
            Mock(
                all=Mock(
                    return_value=[
                        (
                            uuid4(),
                            "AI Engineer",
                            location,
                            "Example",
                            country,
                            state,
                            remote,
                            offices,
                        )
                        for location, country, state, remote, offices in metadata
                    ]
                )
            ),
            Mock(all=Mock(return_value=[])),
            Mock(all=Mock(return_value=[("AI Engineer", *row, 1) for row in metadata])),
        ]
    )

    stats = await posting_stats(session, StatsRequest(roles=AI, share_work_mode=REMOTE))

    assert stats.total == await _open_area_total(session, area=True) == 3
    assert stats.matching == 1


@pytest.mark.parametrize(
    ("question", "kind", "roles", "window"),
    [
        ("how many new jobs this week", "counts", (), "this week"),
        ("new AI engineer jobs today", "counts", AI, "today"),
        ("number of new AI engineer jobs today", "counts", AI, "today"),
        ("AI engineer jobs in the last 3 days", "counts", AI, "3 days"),
        ("average salary of AI engineer jobs", "salary", AI, None),
        ("highest paying AI engineer jobs", "top paid", AI, None),
        ("what skills do AI engineer jobs ask for", "skills", AI, None),
        ("top skills for data engineer", "skills", DATA, None),
    ],
)
def test_new_statistics_questions(question, kind, roles, window):
    plan = parse_stat_question(question)
    assert plan is not None
    assert plan.kind == kind
    assert plan.requests[0].roles == roles
    assert plan.requests[0].first_seen == window


@pytest.mark.parametrize("question", ["number of ML engineer jobs", "AI engineer jobs count"])
async def test_explicit_card_counts(question, monkeypatch):
    from apps.api.chat_facts import is_self_contained_count
    from apps.api.routers import chat
    from packages.core.schemas import ChatRequest
    from packages.matching.retrieve import Retrieval
    from packages.matching.stat_question import card_count_query

    found = Retrieval(
        attempted=True,
        role_total=264,
        kinds=(("AI engineer", 116), ("machine learning engineer", 148)),
    )

    async def retrieve(session, query, *, lexical_only, **kwargs):
        assert lexical_only
        assert query == card_count_query(question)
        assert query.startswith("how many ")
        return found

    monkeypatch.setattr(chat, "retrieve", retrieve)
    assert is_self_contained_count(question)
    ready = await chat.prepare(ChatRequest(message=question), None)
    assert isinstance(ready, chat.Ready)
    assert ready.found is found
    assert ready.factual_answer is not None
    assert ready.factual_answer.startswith("264 AI / ML engineer jobs.")
    if question.startswith("AI"):
        assert "116 of them are titled AI engineer" in ready.factual_answer


@pytest.mark.parametrize(
    ("question", "lead"),
    [
        ("AI engineer jobs today", "6 AI / ML engineer jobs were first seen by the app today."),
        (
            "average salary of AI engineer jobs",
            "Typical yearly pay is $110,000 to $150,000 in USD.",
        ),
        (
            "what skills do AI engineer jobs ask for",
            "Python is the top required skill for AI / ML engineer jobs (3 jobs).",
        ),
    ],
)
async def test_new_stats_read_postings_once(question, lead):
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from apps.api.chat_stats import answer_stat_question
    from packages.matching.stat_question import QuestionKind

    plan = parse_stat_question(question)
    assert plan is not None
    ids = [uuid4() for _ in range(6)]
    rows = []
    for index, ident in enumerate(ids):
        title = "AI Engineer" if index < 2 else "Machine Learning Engineer"
        row = (ident, title, "San Jose, CA", "Example", "US", "CA", False, None)
        if plan.kind is QuestionKind.COUNTS:
            row += (datetime.now(UTC),)
        elif plan.kind is QuestionKind.SALARY:
            row += (110_000 if index < 5 else None, 150_000 if index < 5 else None)
        rows.append(row)
    results = [Mock(all=Mock(return_value=rows))]
    if plan.kind is QuestionKind.SKILLS:
        results.append([(ident, "Python") for ident in ids[:3]] + [(ids[3], None)])
    session = Mock(execute=AsyncMock(side_effect=results))

    reply = await answer_stat_question(session, plan)

    assert reply.splitlines()[0] == lead
    assert (
        "2 of them are titled AI engineer; the rest are related titles such as "
        "machine learning engineer." in reply
    )
    assert session.execute.await_count == len(results)
    if plan.kind is QuestionKind.SKILLS:
        assert "The app has read 4 of 6 AI / ML engineer jobs." in reply
        sql = str(session.execute.await_args_list[1].args[0])
        assert "posting_skills.strength" in sql
        assert "posting_skill_reads" in sql


async def test_market_salary_precedes_retrieval_and_owner_salary_is_refused(monkeypatch):
    from apps.api import chat_stats
    from apps.api.routers import chat
    from packages.core.schemas import ChatReply, ChatRequest
    from packages.matching.stats_schema import PostingStats

    async def stats(session, requests):
        return (PostingStats(scope="", total=10, salary_count=4),)

    async def unexpected(*args, **kwargs):
        pytest.fail("Salary replies should not retrieve passages")

    monkeypatch.setattr(chat_stats, "posting_stats_many", stats)
    monkeypatch.setattr(chat, "retrieve", unexpected)
    market = await chat.prepare(ChatRequest(message="average salary of AI engineer jobs"), None)
    personal = await chat.prepare(ChatRequest(message="What is my salary?"), None)

    assert isinstance(market, ChatReply)
    assert market.provider == "facts"
    assert market.reply.startswith("4 of 10 AI / ML engineer jobs list a yearly salary in USD,")
    assert "$" not in market.reply
    assert isinstance(personal, ChatReply)
    assert personal.provider == "refused"
