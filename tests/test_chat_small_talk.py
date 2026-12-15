"""A greeting, and a letter's opening, are not questions about postings.

Found by the 50-question A1 benchmark on 2026-12-14. Both were routed in
code, before any model was asked:

    "Good morning!"                                 searched: 33 postings
        mention "morning", and a title says it
    "How do I write a strong cover letter opening?" searched: "opening" is a
        job word, and the model was handed 30 postings to choose from

The model chose none in either case. What a later change could undo: a whole
message that is only a pleasantry is not searched, and a letter's opening is
not a job opening. A greeting with a question after it still is, and so is
every other "opening".
"""

from __future__ import annotations

import pytest

from packages.matching.retrieve import retrieve
from tests.test_chat_title_words import _company, _posting


async def _shift_postings(session):
    company = await _company(session, "Brightside")
    await _posting(session, company, "Morning Shift Barista", "Open the cafe at dawn.")
    await _posting(session, company, "Thanks Coordinator", "Write donor letters.")
    await _posting(
        session,
        company,
        "Python Engineer",
        "Python services. Openings for strong writers of cover letter openings.",
    )


@pytest.mark.parametrize(
    "question",
    [
        "Good morning!",
        "good morning",
        "Thanks!",
        "Thanks, that's all for now",
        "Thank you so much.",
        "Hi there",
        "Bye!",
    ],
)
async def test_a_message_that_is_only_a_pleasantry_is_not_searched(db_session, question):
    await _shift_postings(db_session)

    found = await retrieve(db_session, question)

    assert found.attempted is False, question
    assert found.passages == ()


@pytest.mark.parametrize(
    "question",
    [
        "How do I write a strong cover letter opening?",
        "What makes a good opening paragraph?",
        "Tips for the opening paragraph of my cover letter",
    ],
)
async def test_the_opening_of_a_letter_is_not_a_job_opening(db_session, question):
    await _shift_postings(db_session)

    found = await retrieve(db_session, question)

    assert found.attempted is False, question


@pytest.mark.parametrize(
    "question",
    [
        "Good morning! Any Python jobs?",
        "Thanks! Show me Python openings.",
        "Morning Shift Barista",
        "Any openings for Python?",
        "Which jobs ask for a cover letter?",
    ],
)
async def test_a_question_after_the_greeting_is_still_searched(db_session, question):
    await _shift_postings(db_session)

    found = await retrieve(db_session, question)

    assert found.attempted is True, question


async def test_a_company_named_like_a_greeting_is_still_found(db_session):
    """A registry name is read before the greeting rule (codex-1, 2026-12-14)."""
    company = await _company(db_session, "Good Afternoon")
    job = await _posting(db_session, company, "Inventory Specialist", "Track packaging stock.")

    found = await retrieve(db_session, "Good Afternoon", lexical_only=True)

    assert found.attempted is True
    assert job.id in {p.posting_id for p in found.passages}


async def test_an_opening_line_cook_is_a_job(db_session):
    """ "Opening line" is a kitchen's as well as a letter's, so it is not taken out."""
    company = await _company(db_session)
    job = await _posting(
        db_session, company, "Prep Cook", "We need prep cooks for the opening line."
    )

    found = await retrieve(db_session, "Any opening line cook shifts?", lexical_only=True)

    assert found.attempted is True
    assert job.id in {p.posting_id for p in found.passages}


def test_a_long_run_of_spaces_is_read_in_linear_time():
    """CodeQL py/polynomial-redos on PR #421: overlapping whitespace quantifiers
    made a whole-message match quadratic, 0.39 s at 8,000 spaces and 4x per
    doubling. The message is the owner's input, so it is read in one pass."""
    import time

    from packages.matching.retrieve import _is_pleasantry

    started = time.perf_counter()
    for text in ("thanks" + " " * 200_000 + "x", "thanks," + " ," * 100_000 + "x"):
        assert _is_pleasantry(text) is False
    assert time.perf_counter() - started < 0.5
    assert _is_pleasantry("  Thanks ,   that's  all   for now !  ")
