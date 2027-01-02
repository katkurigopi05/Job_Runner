"""A question that asks for a sentence on each job gets one, and a place is a place.

The owner asked for two jobs in California and a sentence on each, 2027-01-01,
and got counts, eight jobs and their raw text.
"""

from __future__ import annotations

import pytest

from apps.api.routers import chat
from packages.core.config import get_settings
from packages.core.schemas import ChatReply, ChatRequest
from packages.matching import retrieve as R
from packages.matching.retrieve import retrieve
from tests.test_chat_title_words import _company, _posting


@pytest.fixture(autouse=True)
def _rules_only(monkeypatch):
    monkeypatch.setattr(R, "get_reranker", lambda: None)
    monkeypatch.setattr(get_settings(), "chat_qwen_search", False)
    monkeypatch.setattr(get_settings(), "chat_qwen_only", False)
    monkeypatch.setattr(get_settings(), "chat_semantic_candidates", False)
    monkeypatch.setattr(get_settings(), "chat_kaggle_prose", True)


async def _analysts(session):
    places = {
        "la": ("Data Analyst", "Los Angeles, CA"),
        "sd": ("Data Analyst", "San Diego, CA"),
        "remote": ("Data Analyst", "Remote - US"),
    }
    jobs = {}
    for name, (title, location) in places.items():
        company = await _company(session, f"Acme {name}")
        jobs[name] = await _posting(session, company, title, "Must know SQL.")
        jobs[name].location = location
    await session.commit()
    return jobs


async def test_a_city_outside_the_bay_area_is_a_place(worker_session) -> None:
    jobs = await _analysts(worker_session)
    found = await retrieve(worker_session, "data analyst jobs in Los Angeles")
    assert [p.posting_id for p in found.passages] == [jobs["la"].id]
    assert not found.beyond_role
    assert found.place_name == "Los Angeles"


async def test_the_state_is_a_place_and_its_jobs_come_first(worker_session) -> None:
    jobs = await _analysts(worker_session)
    found = await retrieve(worker_session, "data analyst jobs in California")
    assert not found.beyond_role
    order = [p.posting_id for p in found.passages]
    assert set(order[:2]) == {jobs["la"].id, jobs["sd"].id}
    assert order[2:] == [jobs["remote"].id]


@pytest.mark.parametrize(
    "question",
    [
        "Find two data analyst jobs in California and say in one sentence each what they need",
        "Top 2 data analyst roles, one line each",
        "Are there any jobs for data analysts? Say what each one needs in a few words",
    ],
)
async def test_a_question_that_wants_sentences_is_not_answered_with_a_list(
    worker_session, question
) -> None:
    await _analysts(worker_session)
    ready = await chat.prepare(ChatRequest(message=question, provider="kaggle"), worker_session)
    assert isinstance(ready, chat.Ready)
    assert ready.factual_answer is None
    assert ready.selection_evidence
    assert set(ready.job_texts.values()) == {"Must know SQL."}


@pytest.mark.parametrize("question", ["data analyst jobs", "How many data analyst jobs are there?"])
async def test_a_list_or_a_count_is_still_answered_in_code(worker_session, question) -> None:
    await _analysts(worker_session)
    ready = await chat.prepare(ChatRequest(message=question, provider="kaggle"), worker_session)
    assert isinstance(ready, ChatReply) or ready.factual_answer is not None


async def test_an_employer_with_the_state_in_its_name_is_still_found(worker_session) -> None:
    jobs = await _analysts(worker_session)
    campus = await _company(worker_session, "University of California")
    wanted = await _posting(worker_session, campus, "Archivist", "Keep the records.")
    wanted.location = "Remote - US"
    await worker_session.commit()
    found = await retrieve(worker_session, "University of California jobs")
    assert [p.posting_id for p in found.passages] == [wanted.id]
    assert jobs
