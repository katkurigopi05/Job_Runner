"""Counts asked for in many words, over fourteen fictional postings labelled by hand.

The expected sets come from the owner's brief of 2026-12-24, never from the code
under test: each question names the letters it should count, and the answer is
checked against the postings listed under it before its number is read.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from packages.core.models import Company, Posting

SF, OAK, SJ, LA, SD = (
    "San Francisco, CA",
    "Oakland, CA",
    "San Jose, CA",
    "Los Angeles, CA",
    "San Diego, CA",
)
ROWS = {
    "A": ("AI Engineer", "Acorn", SF),
    "B": ("Senior AI Engineer", "Acorn", OAK),
    "C": ("AI Engineer", "Birch", "Remote - US"),
    "D": ("Machine Learning Engineer", "Cedar", SJ),
    "E": ("ML Engineer", "Elm", "Remote - US"),
    "F": ("Artificial Intelligence Engineer", "Fir", LA),
    "G": ("AI Engineer", "Grove", "Boston, MA (on-site)"),
    "H": ("AI Engineer", "Hazel", "London, UK"),
    "I": ("AI Engineer", "Ivy", None),
    "J": ("AI Engineer", "Juniper", "Sacramento, CA"),
    "K": ("Database Engineer", "Kite", SD),
    "L": ("Data Engineer", "Larch", SD),
    "M": ("Software Engineer", "Maple", "Remote - US"),
    "N": ("AI Engineer", "Acorn", SF),
}


@pytest.fixture(autouse=True)
def no_models(monkeypatch):
    """Counting has to work with every model and every embedder unavailable."""
    from apps.api.routers import chat
    from packages.core.config import get_settings
    from packages.matching import retrieve as R

    # The owner's standing area: a posting that states no place is left out.
    monkeypatch.setenv("SEARCH_UNSTATED_LOCATION", "false")
    get_settings.cache_clear()

    def refuse(*args, **kwargs):
        raise AssertionError("a count reached a model")

    monkeypatch.setattr(chat, "provider_for", refuse)
    monkeypatch.setattr(chat, "_encoders", refuse, raising=False)
    monkeypatch.setattr(R, "get_reranker", lambda: None)
    monkeypatch.setattr(R, "_encoders", lambda *args: {})


@pytest.fixture
async def jobs(committing_sessionmaker, client):
    async with committing_sessionmaker() as session:
        employers = {}
        for name in dict.fromkeys(row[1] for row in ROWS.values()):
            employers[name] = Company(name=name, ats_type="greenhouse")
            session.add(employers[name])
        await session.flush()
        for letter, (title, company, location) in ROWS.items():
            session.add(
                Posting(
                    company_id=employers[company].id,
                    title=title,
                    location=location,
                    url=f"https://jobs.example.test/{letter}",
                    description_raw="Work with an AI Engineer."
                    if letter == "M"
                    else "A role on a small team.",
                    content_hash=letter,
                    closed_at=datetime.now(UTC) if letter == "J" else None,
                )
            )
        await session.commit()
    return client


async def ask(client, question, *earlier):
    body = {"message": question, "history": [{"question": q, "answer": "x"} for q in earlier]}
    response = await client.post("/chat", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def letters(reply) -> str:
    return "".join(sorted(source["url"][-1] for source in reply["sources"]))


def number(reply) -> int:
    return int(re.match(r"[\d,]+", reply["reply"])[0].replace(",", ""))


@pytest.mark.parametrize(
    "question",
    [
        "how many AI Engineer jobs are in our db",
        "Count AI Engineer jobs in our database",
        "What is the number of AI engineer jobs in our DB?",
        "Give me the total for AI Engineer roles",
        "What’s our AI Engineer job count?",
        "AI Engineer vacancies on file — total?",
        "AI engineer: how many?",
        "tell me how many ai engineers jobs we got",
        "In our database, how many openings are there for AI engineers?",
        "do we have any AI engineer jobs?",
        "hw many AI enginer jobs",
        "AI ENGINEER JOBS COUNT",
        "how many posting on AI Engineer",
    ],
)
@pytest.mark.parametrize("earlier", [(), ("what's the weather like",)])
async def test_one_question_in_many_words_has_one_answer(jobs, question, earlier):
    reply = await ask(jobs, question, *earlier)
    assert letters(reply) == "ABCN"
    assert number(reply) == 4
    assert "“AI engineer” in the title in your search area" in reply["reply"]
    assert "The wider AI / ML engineer group has 7, including those 4." in reply["reply"]
    assert "California in any working mode, or remote in the US" in reply["reply"]
    assert reply["provider"] == "facts"


@pytest.mark.parametrize(
    ("question", "counted"),
    [
        ("how many jobs with the exact title AI Engineer", "ACN"),
        ("how many jobs with the exact title AI Engineer everywhere", "ACGHIN"),
        ("how many AI Engineer jobs everywhere, not just my search area", "ABCGHIN"),
        ("how many jobs in the AI/ML engineer family", "ABCDEFN"),
        ("how many AI/ML engineer jobs in every location", "ABCDEFGHIN"),
        ("how many jobs are in our db", "ABCDEFKLMN"),
        ("how many database engineer jobs", "K"),
        ("how many data engineer jobs are there", "L"),
        ("how many jobs mention AI Engineer in the description", "M"),
        ("how many AI Engineer jobs excluding ML roles", "ABCN"),
        ("how many AI Engineer jobs including closed ones", "ABCJN"),
        ("how many closed AI Engineer jobs", "J"),
        ("how many senior AI Engineer jobs", "B"),
        ("how many remote AI Engineer jobs", "C"),
        ("how many on-site AI Engineer jobs", "ABN"),
        ("how many AI Engineer jobs at Acorn", "ABN"),
        ("how many jobs does Acorn have", "ABN"),
        ("how many AI engineer jobs in San Francisco", "AN"),
        ("how many jobs in San Diego", "KL"),
        ("how many machine learning engineer jobs", "DE"),
        ("how many ML engineer jobs", "DE"),
        ("how many openings for artificial intelligence engineers do we have?", "F"),
        ("how many software engineer jobs", "M"),
    ],
)
async def test_each_predicate_counts_its_own_postings(jobs, question, counted):
    reply = await ask(jobs, question)
    assert letters(reply) == counted
    assert number(reply) == len(counted)


async def test_a_place_outside_the_search_area_says_so(jobs):
    reply = await ask(jobs, "how many AI engineer jobs in Boston")
    assert number(reply) == 0
    assert "1 more is outside your search area." in reply["reply"]


async def test_a_conversation_keeps_its_postings(jobs):
    first = "how many AI Engineer jobs are in our db"
    remote = await ask(jobs, "Of those, how many are remote?", first)
    assert letters(remote) == "C"
    grouped = await ask(jobs, "Break that down by company", first)
    assert "- Acorn: 3" in grouped["reply"] and "- Birch: 1" in grouped["reply"]
    share = await ask(jobs, "What percentage is that?", first)
    assert "40%" in share["reply"] and "4 of 10" in share["reply"].replace("the ", "")
    narrowed = await ask(jobs, "What percentage is that?", first, "Of those, how many are remote?")
    assert "25%" in narrowed["reply"]
    other = await ask(jobs, "what about data engineer", first)
    assert letters(other) == "L"
    fresh = await ask(jobs, "how many software engineer jobs", first)
    assert letters(fresh) == "M"


async def test_employers_are_counted_apart_from_postings(jobs):
    reply = await ask(jobs, "how many companies are hiring AI engineers")
    assert reply["reply"].startswith("2 employers have open postings with “AI engineer”")
    assert "(4 postings)" in reply["reply"]


@pytest.mark.parametrize(
    "question",
    ["how many of them are remote?", "what percentage is that?", "break it down by company"],
)
async def test_a_pronoun_with_nothing_behind_it_is_asked_about(jobs, question):
    reply = await ask(jobs, question)
    assert reply["reply"].startswith("I can't tell which jobs you mean.")


async def test_a_filter_it_cannot_read_stops_the_count(jobs):
    reply = await ask(jobs, "how many closed AI engineer jobs without weekend work")
    assert "I did not count" in reply["reply"] and "weekend" in reply["reply"]
    unknown = await ask(jobs, "how many jobs at Umbrella Holdings")
    assert "No employer in the database is called “umbrella holdings”" in unknown["reply"]


async def test_years_of_experience_is_not_a_count_of_jobs():
    from apps.api.chat_facts import is_self_contained_count
    from packages.matching.stat_question import parse_stat_question

    for question in (
        "how many years of experience do AI engineer jobs need",
        "how many jobs should I apply to",
    ):
        assert parse_stat_question(question) is None
        assert not is_self_contained_count(question)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"B": {"closed_at": datetime(2026, 12, 1, tzinfo=UTC)}}, "ACN"),
        ({"L": {"description_raw": "Sits beside an AI Engineer."}}, "ABCN"),
        ({"G": {"location": "Fresno, CA"}}, "ABCGN"),
        ({"A": {"location": "Austin, TX"}}, "BCN"),
        ({"K": {"title": "AI Engineer, Databases"}}, "ABCKN"),
    ],
)
async def test_one_changed_row_changes_only_its_own_count(
    jobs, committing_sessionmaker, change, expected
):
    async with committing_sessionmaker() as session:
        for letter, values in change.items():
            row = await session.scalar(select(Posting).where(Posting.content_hash == letter))
            for name, value in values.items():
                setattr(row, name, value)
        await session.commit()
    reply = await ask(jobs, "how many AI Engineer jobs are in our db")
    assert letters(reply) == expected
    assert number(reply) == len(expected)


async def test_the_stream_gives_the_same_answer(jobs):
    question = "What’s our AI Engineer job count?"
    whole = await ask(jobs, question)
    response = await jobs.post("/chat/stream", json={"message": question})
    frames = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    reply = next(frame["reply"] for frame in frames if frame.get("type") == "done")
    assert reply["reply"] == whole["reply"]
    assert letters(reply) == "ABCN"


async def test_dates_say_which_date_they_mean():
    from apps.api.chat_stats import describe
    from packages.matching.stat_question import parse_stat_question

    added = parse_stat_question("how many jobs were added last week").requests[0]
    posted = parse_stat_question("how many jobs were posted last week").requests[0]
    assert (added.first_seen, added.published) == ("last week", None)
    assert (posted.first_seen, posted.published) == (None, "last week")
    assert "first seen by the app last week (" in describe(added)
    assert "posted last week (" in describe(posted)
