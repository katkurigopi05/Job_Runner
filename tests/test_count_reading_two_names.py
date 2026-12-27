"""A form that says one limit twice, or files the second of two employers in the wrong place."""

from __future__ import annotations

import pytest

from apps.api.count_reading import read_with_model
from packages.core.models import Company, Posting
from packages.matching.stat_plan import QuestionKind
from tests.test_count_reading import Answers, plan


def counts(**jobs):
    return {"asks": "count", "jobs": jobs}


@pytest.fixture
async def shops(db_session):
    companies = [Company(name=name) for name in ("Acorn Labs", "Birchwood", "Cedarline")]
    db_session.add_all(companies)
    await db_session.flush()
    db_session.add_all(
        Posting(
            company_id=company.id,
            title=title,
            location="Oakland, CA",
            url=f"https://x.test/{company.name}/{title}".replace(" ", "-"),
        )
        for company in companies
        for title in ("Welder", "Nurse")
    )
    await db_session.flush()
    return db_session


@pytest.mark.parametrize(
    ("question", "skills", "phrase"),
    [
        (
            "How many jobs talk about both Python and Docker in the description?",
            ["Python", "Docker"],
            "Python and Docker",
        ),
        ("ads mentioning Docker with Python, number", ["Docker", "Python"], "docker with python"),
        (
            "number of postings that need Python, Docker and Terraform",
            ["Python", "Docker", "Terraform"],
            "Python, Docker and Terraform",
        ),
        ("how many gigs say postgres in the text", ["PostgreSQL"], "postgres"),
        (
            "both Python and Docker have to be in the text, count",
            ["Python", "Docker"],
            "both Python and Docker",
        ),
    ],
)
async def test_a_phrase_of_the_skills_already_named_is_no_second_limit(question, skills, phrase):
    read = await plan(question, counts(skills=skills, description_says=phrase))
    assert read.requests[0].mentions is None
    assert len(read.requests[0].skills) == len(skills)


@pytest.mark.parametrize(
    ("question", "skills", "phrase"),
    [
        ("jobs with Python that mention visa support, count", ["Python"], "visa support"),
        ("ads that need Python and mention Python mentoring", ["Python"], "Python mentoring"),
        (
            "count ads with the exact phrase Python and Docker",
            ["Python", "Docker"],
            "Python and Docker",
        ),
        ('count ads that say "Python and Docker"', ["Python", "Docker"], "Python and Docker"),
        ("count ads that mention Python or Docker", ["Python", "Docker"], "Python or Docker"),
        ("count ads that say Python and Docker", [], "Python and Docker"),
    ],
)
async def test_a_phrase_that_says_more_is_still_a_limit(question, skills, phrase):
    read = await plan(question, counts(skills=skills, description_says=phrase))
    assert read.requests[0].mentions == phrase.casefold()


SECOND_AS_TITLE = counts(employer="Acorn Labs", more_titles=["Birchwood"])


@pytest.mark.parametrize(
    ("question", "form", "is_summed"),
    [
        (
            "Acorn Labs and Birchwood, how many open jobs do they have between them?",
            SECOND_AS_TITLE,
            True,
        ),
        ("number of ads at Acorn Labs or Birchwood", SECOND_AS_TITLE, False),
        ("Acorn Labs plus Birchwood: job count combined", SECOND_AS_TITLE, True),
        (
            "tally the jobs over at Birchwood and Acorn Labs",
            counts(employer="Birchwood", more_titles=["Acorn Labs"]),
            False,
        ),
        (
            "the jobs count for Acorn Labs and Birchwood",
            counts(employer="Acorn Labs and Birchwood"),
            False,
        ),
        (
            "the jobs count for Acorn Labs and Birchwood",
            counts(employer="Acorn Labs", title="Birchwood"),
            False,
        ),
    ],
)
async def test_the_second_employer_is_counted_too(shops, question, form, is_summed):
    read = await read_with_model(Answers(form), question, [], shops)
    assert {request.company for request in read.requests} == ({"acorn labs", "birchwood"}), read
    assert all(not request.title and not request.any_titles for request in read.requests)
    assert read.is_summed is is_summed


async def test_what_both_employers_share_is_kept_for_both(shops):
    form = counts(employer="Acorn Labs", more_titles=["Birchwood"], work_mode="remote")
    question = "Acorn Labs and Birchwood, how many remote jobs between them?"
    read = await read_with_model(Answers(form), question, [], shops)
    assert [request.work_mode.value for request in read.requests] == ["remote", "remote"]


@pytest.mark.parametrize(
    ("question", "form", "missed"),
    [
        (
            "Acorn Labs and Zorblatt, how many jobs do they have between them?",
            counts(employer="Acorn Labs"),
            "zorblatt",
        ),
        (
            "acorn labs and zorblatt, how many jobs do they have between them?",
            {**counts(employer="acorn labs"), "chatter": ["zorblatt"]},
            "zorblatt",
        ),
        (
            "How many jobs at Zorblatt or Acorn Labs?",
            counts(employer="Acorn Labs", more_titles=["Zorblatt"]),
            "zorblatt",
        ),
        (
            "Acorn Labs, Birchwood and Cedarline: jobs count between them",
            counts(employer="Acorn Labs", more_titles=["Birchwood", "Cedarline"]),
            "birchwood",
        ),
        ("How many jobs does Zorblatt have?", counts(), "zorblatt"),
        ("Zorblatt and Quibbley, how many jobs do they have?", counts(), "zorblatt"),
        (
            "Acorn Labs and Birchwood, how many jobs do they have?",
            {**counts(employer="Acorn Labs"), "chatter": ["Birchwood"]},
            "birchwood",
        ),
    ],
)
async def test_a_name_that_cannot_be_counted_is_named_and_nothing_is(shops, question, form, missed):
    read = await read_with_model(Answers(form), question, [], shops)
    assert read.kind is QuestionKind.UNREAD and not read.requests, read
    assert missed in " ".join(read.unread).casefold()


@pytest.mark.parametrize(
    ("question", "form", "company", "title"),
    [
        (
            "Acorn Labs welder ads, number",
            counts(employer="Acorn Labs", more_titles=["welder"]),
            "acorn labs",
            "welder",
        ),
        (
            "Acorn Labs welder ads, number",
            counts(employer="Acorn Labs", title="welder"),
            "acorn labs",
            "welder",
        ),
        ("How Many Welder Jobs Are Open Now?", counts(title="welder"), None, "welder"),
        (
            "I have an interview at Acorn Labs on Monday, and wondered how many jobs they have",
            counts(employer="Acorn Labs"),
            "acorn labs",
            None,
        ),
        (
            "My friend works at Acorn Labs and says they're hiring. How many jobs have they?",
            counts(employer="Acorn Labs"),
            "acorn labs",
            None,
        ),
        ("Welder ads, how many? Cheers", counts(title="welder"), None, "welder"),
        (
            "ads at Acorn Labs and nothing else, count",
            counts(employer="Acorn Labs"),
            "acorn labs",
            None,
        ),
    ],
)
async def test_one_employer_or_one_job_is_read_as_before(shops, question, form, company, title):
    read = await read_with_model(Answers(form), question, [], shops)
    assert len(read.requests) == 1, read
    assert (read.requests[0].company, read.requests[0].title) == (company, title)


async def test_two_jobs_at_one_employer_are_two_jobs(shops):
    form = counts(employer="Acorn Labs", title="welder", more_titles=["nurse"])
    question = "Acorn Labs: welder ads and nurse ads, number"
    read = await read_with_model(Answers(form), question, [], shops)
    assert {request.company for request in read.requests} == {"acorn labs"}
    assert "nurse" in str(read) and "welder" in str(read)
