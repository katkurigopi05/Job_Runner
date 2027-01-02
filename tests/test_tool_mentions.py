"""A tool that is also an employer is the tool where the question uses it as one."""

from __future__ import annotations

import pytest

from packages.matching.retrieve import retrieve
from packages.matching.tool_mentions import is_named_as_a_tool
from tests.test_retrieval_names import _company, _posting, _stats


@pytest.mark.parametrize(
    "question",
    [
        "backend engineer jobs that use Redis",
        "Show me two backend jobs that use Redis and what they ask for",
        "jobs using Kafka, Postgres, Airflow or Redis",
        "roles that require Redis in San Francisco",
        "jobs asking for experience with Redis",
        "jobs that need Redis experience",
        "Which companies want Redis?",
        "anything mentioning redis?",
        "data jobs where I work with Redis",
        "does Stripe use Redis?",
    ],
)
def test_it_is_the_tool(question: str) -> None:
    assert is_named_as_a_tool("Redis", question)


@pytest.mark.parametrize(
    "question",
    [
        "jobs at Redis",
        "Redis jobs",
        "Is Redis hiring?",
        "What does Redis need?",
        "I want Redis jobs",
        "I want Redis",
        "I need a job at Redis",
        "jobs that use Kafka at Redis",
        "Does Redis use Kafka?",
        "Redis roles that use Redis",
        "companies like Redis",
        "What do you know about Redis?",
        "backend engineer, Redis",
        "jobs that use Kafka",
    ],
)
def test_it_is_the_employer_or_is_not_named(question: str) -> None:
    assert not is_named_as_a_tool("Redis", question)


def test_working_with_an_employer_is_not_using_a_tool() -> None:
    assert not is_named_as_a_tool("Acme", "I would enjoy working with Acme")
    assert is_named_as_a_tool("Hugging Face", "jobs that use Hugging Face models")


async def test_jobs_that_use_it_are_other_employers_too(db_session) -> None:
    redis = await _company(db_session, "Redis")
    theirs = await _posting(db_session, redis, "Account Executive", "Sell Redis.")
    acme = await _company(db_session, "Acme")
    wanted = await _posting(db_session, acme, "Backend Engineer", "We cache with Redis.")
    await _posting(db_session, acme, "Backend Engineer II", "We use Java.")
    await _stats(db_session, redis=4, java=10)

    found = await retrieve(db_session, "backend engineer jobs that use Redis")
    assert found.companies == ()
    assert found.beyond_role == ("Redis",)
    assert found.passages[0].posting_id == wanted.id

    found = await retrieve(db_session, "jobs at Redis")
    assert found.companies == ("Redis",)
    assert [p.posting_id for p in found.passages] == [theirs.id]
