"""A posting's role, read from its title, picks that role's base résumé.

On 2026-12-04 the owner saved ten role bases made from one general base. Each
backs the same required skills as the general one and shares most of its
text, so the coverage count tied and the cosine sat inside `MIN_MARGIN`: the
profile's own résumé won, and a sample of 80 postings got their role's base 6
times. The role now breaks that tie, after coverage and before similarity: a
résumé that backs more of the posting's direct requirements still wins.
"""

from __future__ import annotations

import pytest

from packages.core.models import Candidate, Resume
from packages.matching.embed import LexicalEmbedder
from packages.matching.pick_resume import choose_base_resume
from tests.test_pick_resume import BACKEND, ML, _candidate, _profile, _resume
from tests.test_pick_resume_coverage import INFRA, INFRA_POSTING, ML_WITH_ANSIBLE, PYTHON_POSTING

pytestmark = pytest.mark.asyncio


async def _role_base(
    session, candidate: Candidate, lines: list[str], version: int, role: str
) -> Resume:
    resume = await _resume(session, candidate, lines, version)
    resume.role = role
    await session.flush()
    return resume


async def test_the_roles_base_wins_the_tie_the_profiles_own_used_to_win(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    backend = await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="Senior Backend Engineer (Remote)",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == backend.id
    assert "backend engineer" in choice.reason
    assert choice.as_dict()["role"] == "backend_engineer"


async def test_without_a_title_the_profiles_own_still_wins(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")

    choice = await choose_base_resume(
        db_session, _profile(candidate, base=general), PYTHON_POSTING, embedder=LexicalEmbedder()
    )

    assert choice is not None and choice.resume_id == general.id
    assert "profile's own" in choice.reason
    assert "role" not in choice.as_dict()


async def test_a_title_the_role_table_does_not_know_changes_nothing(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="Solutions Consultant",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == general.id


async def test_a_base_for_another_role_gets_no_preference(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    await _role_base(db_session, candidate, BACKEND, 2, "data_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="Backend Engineer",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == general.id


async def test_backing_more_requirements_still_beats_the_role(db_session) -> None:
    """The ML base backs neither required tool; the unlabelled one backs both."""
    candidate = await _candidate(db_session)
    await _role_base(db_session, candidate, ML_WITH_ANSIBLE, 1, "machine_learning_engineer")
    infra = await _resume(db_session, candidate, INFRA, 2)

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=None),
        INFRA_POSTING,
        title="Machine Learning Engineer",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == infra.id
    assert "2 of 2" in choice.reason


async def test_two_bases_for_one_role_are_decided_by_similarity(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    closer = await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")
    await _role_base(db_session, candidate, [*ML, "Python"], 3, "backend_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="Backend Engineer",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == closer.id
