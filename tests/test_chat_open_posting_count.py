"""'How many jobs are available?' is answered with the counts, in code.

The question names nothing to search for, so it was not searched, and the
model said it could not give a total (seen 2026-11-02 on Kaggle's Qwen3.8
27B). The totals are the percentage answer's denominator, already counted
in code under the same area rule.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest

from packages.core.models import Company, Posting
from packages.llm.provider import StubProvider
from packages.matching import retrieve as R

ASKED = "how many job posting are available"


@pytest.fixture(autouse=True)
def no_models(monkeypatch):
    monkeypatch.setattr(R, "get_reranker", lambda: None)
    monkeypatch.setattr(R, "_encoders", lambda *args: {})


async def posting(
    session,
    title,
    location="San Francisco, CA",
    *,
    company=None,
    closed=False,
    description="A role.",
    ats="greenhouse",
):
    if company is None:
        company = Company(name="ExampleCo " + uuid.uuid4().hex[:8], ats_type=ats)
        session.add(company)
        await session.flush()
    session.add(
        Posting(
            company_id=company.id,
            title=title,
            location=location,
            url="https://jobs.example.test/" + uuid.uuid4().hex,
            description_raw=description,
            content_hash=uuid.uuid4().hex,
            closed_at=datetime.now(UTC) if closed else None,
        )
    )
    await session.flush()
    return company


async def corpus(session) -> None:
    """Five open postings at four companies, three in the search area; one closed."""
    acme = await posting(session, "Data Engineer")
    await posting(session, "Designer", "Oakland, CA", company=acme)
    await posting(session, "ML Engineer", "London, United Kingdom")
    await posting(session, "Data Analyst", "Boston, MA")
    await posting(session, "Product Manager", "Remote - US")
    await posting(session, "AI Engineer", closed=True)


@pytest.mark.parametrize(
    "question",
    [
        ASKED,
        "How many jobs are there?",
        "how many open postings do we have",
        "How many roles are open right now?",
        "how many jobs in db",
        "how many jobs are in database?",
    ],
)
async def test_a_count_of_postings_that_names_nothing_gets_the_totals(db_session, question):
    await corpus(db_session)

    found = await R.retrieve(db_session, question)

    assert not found.attempted
    assert found.totals is not None
    assert found.totals.open_total == 5
    assert found.totals.companies == 4
    assert found.totals.in_area == 3


async def test_without_how_many_it_is_still_not_searched(db_session):
    await corpus(db_session)

    found = await R.retrieve(db_session, "which jobs are available")

    assert found.unnamed
    assert found.totals is None


async def test_a_count_that_names_a_role_is_still_a_search(db_session):
    await corpus(db_session)

    found = await R.retrieve(db_session, "how many data engineer jobs are there")

    assert found.attempted
    assert found.totals is None


@pytest.mark.parametrize(
    "question",
    ["how many sde jobs in db", "how many sde jobs in database?", "show me sde jobs in db"],
)
async def test_where_the_jobs_are_kept_is_not_a_search_word(db_session, question):
    await posting(db_session, "Software Engineer", description="Builds web pages.")
    await posting(db_session, "Software Engineer", description="Tunes the db.")

    named = await R.retrieve(
        db_session, "how many sde jobs" if "how" in question else "show me sde jobs"
    )
    found = await R.retrieve(db_session, question)

    assert found == named


@pytest.mark.parametrize(
    ("question", "kept"),
    [
        ("jobs in database", True),
        ("how many jobs in databases", True),
        ("how many database administrator jobs", True),
        ("how many jobs that mention db", True),
        ("sde jobs in db", False),
        ("how many jobs in db?", False),
    ],
)
def test_a_database_job_is_still_asked_for(question, kept):
    asked = R._without_storage(question)

    assert (asked == question) is kept


def test_the_facts_carry_each_count_with_its_scope():
    from apps.api.chat_facts import count_facts, render_totals

    found = R.Retrieval(
        attempted=False,
        unnamed=True,
        area="California on-site or remote",
        totals=R.OpenTotals(open_total=26263, companies=728, in_area=14512),
    )

    facts = {fact.key: fact for fact in count_facts(found)}

    assert facts["open_total"].value == 26263
    assert facts["open_total"].scope == "all open postings"
    assert facts["open_companies"].unit == "companies"
    assert facts["in_area"].value == 14512
    assert facts["in_area"].scope == "your search area"
    text = render_totals(found)
    assert "26263 open postings from 728 companies" in text
    assert "14512 of them are in your search area" in text


@pytest.mark.parametrize("route", ["/chat", "/chat/stream"])
async def test_the_reply_is_the_count_and_no_model_is_asked(
    worker_session, client, monkeypatch, route
):
    import apps.api.routers.chat as chat

    await corpus(worker_session)
    await worker_session.commit()

    class Refuses(StubProvider):
        async def complete(self, system, user, **kwargs):
            pytest.fail("A count is computed, never asked of a model")

    monkeypatch.setattr(chat.llm_router, "build_provider", lambda name: Refuses())

    response = await client.post(route, json={"message": ASKED})

    assert response.status_code == 200
    if route.endswith("stream"):
        frames = [json.loads(line) for line in response.text.splitlines() if line.strip()]
        body = next(frame["reply"] for frame in frames if frame.get("type") == "done")
    else:
        body = response.json()
    assert body["provider"] == "facts"
    assert "5 open postings from 4 companies" in body["reply"]
    assert "3 of them are in your search area" in body["reply"]
    keys = {fact["key"]: fact["value"] for fact in body["count_facts"]}
    assert keys["open_total"] == 5
    assert keys["in_area"] == 3


async def test_a_follow_up_hands_the_model_the_totals_not_silence(worker_session):
    """With history the model answers; it must be given the numbers to repeat."""
    import apps.api.routers.chat as chat
    from packages.core.schemas import ChatRequest

    await corpus(worker_session)
    await worker_session.commit()

    ready = await chat.prepare(
        ChatRequest(
            message=ASKED,
            history=[{"question": "hi", "answer": "Hello."}],
        ),
        worker_session,
    )

    assert isinstance(ready, chat.Ready)
    assert "OPEN POSTINGS: 5 open postings from 4 companies" in ready.prompt
    assert "names no role, skill, company" not in ready.prompt


async def test_my_applications_keep_their_own_answer(worker_session, client, monkeypatch):
    import apps.api.routers.chat as chat

    await corpus(worker_session)
    await worker_session.commit()
    monkeypatch.setattr(chat.llm_router, "build_provider", lambda name: StubProvider())

    response = await client.post("/chat", json={"message": "how many applications do I have"})

    assert response.status_code == 200
    assert "open postings from" not in response.json()["reply"]


# --- Where postings are kept, and whether they have a description (2026-12-08) ---
#
# The owner asked the Kaggle assistant the question below. "data" (from "data
# base"), "description" and "without" were left as search words, so it listed
# data roles instead of counting; whether a posting has a description was not
# counted anywhere.

OWNER_ASKED = (
    "how many jobs are available in our data base and how many of them of with "
    "description and without description"
)


async def described_corpus(session) -> None:
    """Five open postings at three companies, three in the area; three have no text."""
    acme = await posting(session, "Data Engineer")
    await posting(session, "Designer", "Oakland, CA", company=acme)
    workday = await posting(
        session, "Product Manager", "Remote - US", description=None, ats="workday"
    )
    await posting(
        session, "ML Engineer", "London, United Kingdom", company=workday, description=None
    )
    await posting(session, "Data Analyst", "Boston, MA", description=None, ats="oracle")
    await posting(session, "AI Engineer", closed=True, description=None, ats="workday")


async def test_the_owners_question_is_counted_with_and_without_descriptions(db_session):
    # Arrange
    await described_corpus(db_session)

    # Act
    found = await R.retrieve(db_session, OWNER_ASKED)

    # Assert
    assert not found.attempted
    totals = found.totals
    assert totals is not None
    assert (totals.open_total, totals.companies, totals.in_area) == (5, 3, 3)
    assert totals.without_description == 3
    assert totals.in_area_without_description == 1
    assert totals.missing_by_board == (("workday", 2), ("oracle", 1))


@pytest.mark.parametrize(
    "question",
    [
        "how many jobs do we have in the db",
        "how many postings are in our database",
        "How many jobs are stored in the system?",
        "how many roles are in our data base",
    ],
)
async def test_where_postings_are_kept_names_no_job(db_session, question):
    # Arrange
    await described_corpus(db_session)

    # Act
    found = await R.retrieve(db_session, question)

    # Assert
    assert not found.attempted
    assert found.totals is not None and found.totals.open_total == 5
    assert found.totals.without_description is None


@pytest.mark.parametrize(
    "question",
    [
        "how many postings are missing a description",
        "How many jobs have no description?",
        "how many jobs have descriptions",
    ],
)
async def test_a_count_by_description_is_answered_from_the_rows(db_session, question):
    # Arrange
    await described_corpus(db_session)

    # Act
    found = await R.retrieve(db_session, question)

    # Assert
    assert not found.attempted
    assert found.totals is not None and found.totals.without_description == 3


@pytest.mark.parametrize(
    "question",
    [
        "how many database administrator jobs are there",
        "how many jobs mention databases",
        "how many data engineer jobs have a description",
    ],
)
async def test_a_database_job_is_still_a_search(db_session, question):
    # Arrange
    await described_corpus(db_session)

    # Act
    found = await R.retrieve(db_session, question)

    # Assert
    assert found.attempted
    assert found.totals is None


def test_the_reply_and_facts_say_how_many_have_a_description():
    from apps.api.chat_facts import count_facts, render_totals

    # Arrange
    found = R.Retrieval(
        attempted=False,
        unnamed=True,
        area="the United States, and outside California remote only",
        totals=R.OpenTotals(
            open_total=45794,
            companies=900,
            in_area=28068,
            without_description=38616,
            in_area_without_description=22186,
            missing_by_board=(("workday", 36880), ("oracle", 1484), ("rippling", 250)),
        ),
    )

    # Act
    text = render_totals(found)
    facts = {fact.key: fact for fact in count_facts(found)}

    # Assert
    assert (
        "7178 have a description and 38616 do not (36880 Workday, 1484 Oracle, 250 Rippling)."
        in text
    )
    assert "In your search area, 5882 have a description and 22186 do not." in text
    assert facts["with_description"].value == 7178
    assert facts["without_description"].value == 38616
    assert facts["in_area_with_description"].value == 5882
    assert facts["in_area_without_description"].value == 22186
    assert facts["in_area_without_description"].scope == "your search area"


@pytest.mark.parametrize("provider", [None, "kaggle"])
async def test_the_owners_question_is_answered_in_code_on_any_model(
    worker_session, client, monkeypatch, provider
):
    import apps.api.routers.chat as chat

    # Arrange
    await described_corpus(worker_session)
    await worker_session.commit()

    class Refuses(StubProvider):
        async def complete(self, system, user, **kwargs):
            pytest.fail("A count is computed, never asked of a model")

    monkeypatch.setattr(chat.llm_router, "build_provider", lambda name: Refuses())
    body = {"message": OWNER_ASKED} | ({"provider": provider} if provider else {})

    # Act
    response = await client.post("/chat", json=body)

    # Assert
    assert response.status_code == 200
    reply = response.json()
    assert reply["provider"] == "facts"
    assert "5 open postings from 3 companies" in reply["reply"]
    assert "2 have a description and 3 do not (2 Workday, 1 Oracle)" in reply["reply"]
    assert "In your search area, 2 have a description and 1 does not." in reply["reply"]
