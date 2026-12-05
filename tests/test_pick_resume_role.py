"""A posting's role, read from its title, picks that role's base résumé.

On 2026-12-04 the owner saved ten role bases made from one general base. Each
backs the same required skills as the general one and shares most of its
text, so the coverage count tied and the cosine sat inside `MIN_MARGIN`: the
profile's own résumé won, and a sample of 80 postings got their role's base 6
times. The role now breaks that tie, after coverage and before similarity: a
résumé that backs more of the posting's direct requirements still wins.

A posting whose role has no base takes the nearest role's that has one
(`nearest_role.nearest_roles`), and past those the closest role base (owner,
2026-12-04: "if any new role appears it should pick similar or nearest
role"). The general base is chosen only on coverage, or when no role base is
on file.
"""

from __future__ import annotations

import pytest

from packages.core.models import Candidate, Resume
from packages.matching.embed import LexicalEmbedder
from packages.matching.pick_resume import choose_base_resume
from tests.test_pick_resume import BACKEND, DATA, ML, _candidate, _profile, _resume
from tests.test_pick_resume_coverage import INFRA, INFRA_POSTING, ML_WITH_ANSIBLE, PYTHON_POSTING

pytestmark = pytest.mark.asyncio

#: Reads like the backend résumé, under a title the table knows no role in.
PM_POSTING = "Senior Product Manager\nPython, PostgreSQL, Django, REST APIs.\nRequirements\nPython."

#: Both back Python, so the posting's one direct requirement ties them.
DATA_WITH_PYTHON = [*DATA, "Python"]
#: Reads like the data résumé, under a title the table files as DevOps.
SRE_POSTING = (
    "Site Reliability Engineer\n"
    "Keep the Airflow, Spark and Snowflake ETL pipelines and data warehousing running.\n"
    "Requirements\nPython is required."
)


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
    assert choice.as_dict()["role_basis"] == "title"


async def test_a_title_with_no_near_base_gets_the_closest_role_base(db_session) -> None:
    """A consultant's nearest role is solutions engineer; with no base for it, the closest."""
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    backend = await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")
    await _role_base(db_session, candidate, DATA_WITH_PYTHON, 3, "data_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="Solutions Consultant",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == backend.id
    assert "closest role base" in choice.reason
    assert choice.as_dict()["role_basis"] == "closest"


async def test_a_title_the_table_does_not_know_takes_its_groups_nearest_role(
    db_session,
) -> None:
    """A product manager takes the business analyst's base, though backend's reads closer."""
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")
    analyst = await _role_base(db_session, candidate, DATA_WITH_PYTHON, 3, "business_analyst")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PM_POSTING,
        title="Senior Product Manager",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == analyst.id
    assert "product and program management" in choice.reason
    assert choice.as_dict()["role_basis"] == "group"


async def test_a_role_named_past_the_titles_qualifiers_is_its_role(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")
    data = await _role_base(db_session, candidate, DATA_WITH_PYTHON, 3, "data_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="(USA) Staff, Data Engineer",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == data.id
    assert choice.as_dict()["role_basis"] == "named"


async def test_without_a_title_the_closest_role_base_is_chosen(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    backend = await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")

    choice = await choose_base_resume(
        db_session, _profile(candidate, base=general), PYTHON_POSTING, embedder=LexicalEmbedder()
    )

    assert choice is not None and choice.resume_id == backend.id
    assert choice.as_dict()["role_basis"] == "closest"


async def test_a_role_with_no_base_takes_a_related_roles_base(db_session) -> None:
    """DevOps has no base; backend is its nearest neighbour, though data reads closer."""
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    backend = await _role_base(db_session, candidate, BACKEND, 2, "backend_engineer")
    await _role_base(db_session, candidate, DATA_WITH_PYTHON, 3, "data_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        SRE_POSTING,
        title="Site Reliability Engineer",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == backend.id
    assert "devops engineer" in choice.reason and "backend engineer" in choice.reason
    assert choice.as_dict()["role"] == "backend_engineer"
    assert choice.as_dict()["role_basis"] == "related"


async def test_an_unrelated_role_base_is_still_closer_than_the_general_one(db_session) -> None:
    """No backend base and none related to it: the only role base on file is the nearest."""
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    data = await _role_base(db_session, candidate, BACKEND, 2, "data_engineer")

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="Backend Engineer",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == data.id
    assert choice.as_dict()["role_basis"] == "closest"


async def test_with_no_role_base_on_file_the_profiles_own_still_wins(db_session) -> None:
    candidate = await _candidate(db_session)
    general = await _resume(db_session, candidate, BACKEND, 1)
    await _resume(db_session, candidate, BACKEND, 2)

    choice = await choose_base_resume(
        db_session,
        _profile(candidate, base=general),
        PYTHON_POSTING,
        title="Solutions Consultant",
        embedder=LexicalEmbedder(),
    )

    assert choice is not None and choice.resume_id == general.id
    assert "profile's own" in choice.reason
    assert "role" not in choice.as_dict()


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
