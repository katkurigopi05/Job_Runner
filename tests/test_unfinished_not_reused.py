"""A résumé the model did not finish may be sent once and is never reused.

A line can go without an answer three ways: the call failed, the reply was
empty, or the line was refused and its second try failed. The document is kept
for the application it was written for, under no key, so the next run tailors
again. A line the checks refused has had its answer and changes nothing.

Offline. The provider is a stub and the PDFs are rendered for real.
"""

from __future__ import annotations

import pytest

from apps.worker import apply_job
from packages.core.config import get_settings
from packages.core.models import Resume
from packages.llm.provider import LLMError
from packages.tailor import batch
from packages.tailor import compare as compare_mod
from packages.tailor.bullets import tailorable_bullets
from tests.test_tailor_mode_callers import (  # noqa: F401 - fixtures
    _application,
    _kept,
    _owner,
    _posting,
    _routed,
    no_projects,
    targeted,
)
from tests.test_targeted_tailoring import (
    CLASSIFIER,
    DROPS_THE_COUNT,
    HANDBOOK,
    LOADER,
    RESUME,
    Scripted,
)

pytestmark = pytest.mark.asyncio

#: What the model gate raises for a job the model did not pass.
REFUSED_JOB = LLMError("the model did not pass the writing test")


class Replies(Scripted):
    """Answers in order, repeating the last. An exception in the list is raised."""

    def __init__(self, *replies: str | Exception) -> None:
        super().__init__()
        self._replies = replies

    async def complete(self, system, user, *, max_tokens=1024, temperature=0.2) -> str:  # noqa: ANN001
        self.calls.append((system, user))
        reply = self._replies[min(len(self.calls), len(self._replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply


async def _apply_twice(session, monkeypatch, first: Replies):  # noqa: ANN001, ANN202
    """One posting tailored twice: `first` answers the first run, a working model the second."""
    profile, _ = await _owner(session)
    posting = await _posting(session)
    sent = await _application(session, profile, posting)
    _routed(monkeypatch, first)
    before = await apply_job._tailor(session, sent, profile, posting)
    row = await session.get(Resume, sent.tailored_resume_id)

    working = Replies(LOADER)
    _routed(monkeypatch, working)
    after = await apply_job._tailor(session, sent, profile, posting)
    return before, row, after, working


@pytest.mark.parametrize(
    "replies",
    [
        pytest.param((REFUSED_JOB,), id="every_line_failed"),
        pytest.param((CLASSIFIER, REFUSED_JOB, HANDBOOK), id="one_line_of_three_failed"),
        pytest.param((CLASSIFIER, "", HANDBOOK), id="one_reply_was_empty"),
        pytest.param(
            (CLASSIFIER, DROPS_THE_COUNT, REFUSED_JOB, HANDBOOK), id="the_second_try_failed"
        ),
    ],
)
async def test_an_unfinished_resume_is_sent_once_and_tailored_again(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
    replies: tuple[str | Exception, ...],
) -> None:
    before, row, after, working = await _apply_twice(db_session, monkeypatch, Replies(*replies))

    assert before is not None and row is not None, "this application still gets its file"
    assert row.tailored_key is None
    assert after is not None and "reused" not in after
    assert working.calls


async def test_a_line_the_checks_refused_is_reused(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
) -> None:
    first = Replies(CLASSIFIER, DROPS_THE_COUNT, DROPS_THE_COUNT, HANDBOOK)

    before, row, after, working = await _apply_twice(db_session, monkeypatch, first)

    assert before is not None and before["rejected"] == 1
    assert row is not None and row.tailored_key is not None
    assert after is not None and after["reused"] is True
    assert working.calls == []


@pytest.mark.parametrize("setting", ["tailor_summary", "tailor_project_order"])
async def test_an_unanswered_summary_or_order_is_tailored_again(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
    setting: str,
) -> None:
    from packages.tailor import dispatch

    monkeypatch.setattr(get_settings(), setting, True)
    summary = setting == "tailor_summary"
    monkeypatch.setattr(dispatch, "summary_wanted", lambda parsed: summary)
    monkeypatch.setattr(dispatch, "order_wanted", lambda parsed: not summary)
    if summary:
        from packages.tailor import summary as summary_mod

        monkeypatch.setattr(summary_mod, "summary_of", lambda parsed: "Engineer who writes tests.")
    first = Replies(CLASSIFIER, LOADER, HANDBOOK, REFUSED_JOB)

    _, row, after, working = await _apply_twice(db_session, monkeypatch, first)

    assert len(first.calls) == 4
    assert row is not None and row.tailored_key is None
    assert after is not None and "reused" not in after
    assert working.calls


# --------------------------------------------------------------------------
# Who wrote it
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["rewrite", "targeted"])
async def test_no_model_is_named_when_no_call_was_answered(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
    mode: str,
) -> None:
    monkeypatch.setattr(get_settings(), "tailor_mode", mode)

    before, row, _, _ = await _apply_twice(db_session, monkeypatch, Replies(REFUSED_JOB))

    assert before is not None and before["answered_by"] is None
    assert row is not None and row.tailored_by is None


async def test_the_model_is_named_when_one_call_was_answered(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
) -> None:
    first = Replies(CLASSIFIER, REFUSED_JOB)

    before, row, _, _ = await _apply_twice(db_session, monkeypatch, first)

    assert before is not None and before["answered_by"] == "stub"
    assert row is not None and row.tailored_by == "stub"


async def test_a_targeted_line_answered_once_names_its_model(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
    targeted,  # noqa: F811
) -> None:
    """Refused, then no answer: unfinished, but the model did speak."""
    first = Replies(DROPS_THE_COUNT, REFUSED_JOB)

    _, row, _, _ = await _apply_twice(db_session, monkeypatch, first)

    assert row is not None
    assert row.tailored_key is None and row.tailored_by == "stub"


# --------------------------------------------------------------------------
# The other two callers
# --------------------------------------------------------------------------


async def test_the_compared_side_is_not_reused_and_names_no_model(db_session, monkeypatch) -> None:
    _, base = await _owner(db_session)
    posting = await _posting(db_session)
    _, bullets = tailorable_bullets(RESUME)

    async def side(provider: Replies):  # noqa: ANN202
        monkeypatch.setattr(compare_mod, "build_provider", lambda name: provider)
        return await compare_mod.tailor_with(
            db_session,
            provider_name="stub",
            resume=base,
            parsed=RESUME,
            bullets=bullets,
            posting_text=posting.description_raw or "",
            projects=[],
            content_hash=posting.content_hash,
            posting_id=posting.id,
        )

    failed = await side(Replies(REFUSED_JOB))
    working = Replies(LOADER)
    second = await side(working)

    assert failed.resume_id is not None and failed.answered_by is None
    row = await db_session.get(Resume, failed.resume_id)
    assert row is not None and row.tailored_by is None
    assert second.reused is False and working.calls


async def test_the_nightly_run_leaves_a_posting_whose_second_try_failed(db_session) -> None:
    profile, _ = await _owner(db_session)
    match = await _kept(db_session, profile, await _posting(db_session))
    replies = Replies(CLASSIFIER, DROPS_THE_COUNT, REFUSED_JOB, HANDBOOK)

    outcome = await batch.run(db_session, replies, profile_id=str(profile.id))

    assert outcome.failed == 1 and outcome.tailored == 0
    assert match.tailored_resume_id is None
