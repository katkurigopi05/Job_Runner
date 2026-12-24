"""Reusing a tailored résumé instead of buying it twice.

CLAUDE.md §15 named this gap and said when it would start mattering: the moment
tailoring runs on a remote provider. It does — `LLM_PROVIDER=gemini`, and the
audit trail holds 308 uploads and 1,005,518 characters, with 204 uploads on one
day against a ceiling of 200 that §7 has *refuse* rather than downgrade.

Most of these tests are about the key, because the key is the whole design. A
cache that returns the wrong résumé is worse than no cache: the document is
plausible, it is addressed to the right person, and nothing about it looks
wrong — it was simply written for a different job.
"""

from __future__ import annotations

import uuid

import pytest

from packages.core.config import get_settings
from packages.core.models import Candidate, Project, Resume, User
from packages.tailor.cache import find_cached, tailoring_key

RESUME = {"raw_lines": ["Built backend services in Python."]}


def _project(name: str = "repo") -> Project:
    return Project(id=uuid.uuid4(), candidate_id=uuid.uuid4(), source="github", name=name, url="u")


def _key(**over):
    base = dict(
        source_resume_id=uuid.UUID(int=1),
        content_hash="hash-a",
        projects=[],
        provider="gemini",
        model="gemini-2.0",
    )
    base.update(over)
    return tailoring_key(**base)


# --- the key ---------------------------------------------------------------


def test_the_same_inputs_produce_the_same_key() -> None:
    """Without this there is no cache, only a second copy of everything."""
    assert _key() == _key()


def test_pre_claim_guard_cache_cannot_be_reused(monkeypatch) -> None:
    """Both modes must vet again rather than serve a formerly accepted upgrade."""
    for mode in ("rewrite", "targeted"):
        current = _key(mode=mode)
        with monkeypatch.context() as patch:
            patch.setattr("packages.tailor.cache.TAILORING_REVISION", "recovery-v2")
            old = _key(mode=mode)
        assert current != old


def test_an_edited_posting_is_a_different_key() -> None:
    """The failure that matters: serving a résumé written for another job."""
    assert _key() != _key(content_hash="hash-b")


def test_a_different_source_resume_is_a_different_key() -> None:
    """Uploading a new résumé must not keep sending the old one's tailoring."""
    assert _key() != _key(source_resume_id=uuid.UUID(int=2))


def test_a_different_model_is_a_different_key() -> None:
    """Same inputs through another model is not the same document."""
    assert _key() != _key(model="gemini-3.0")
    assert _key() != _key(provider="ollama")


def test_attaching_a_project_is_a_different_key() -> None:
    """A GitHub sync that adds a repository changes what gets rendered."""
    assert _key() != _key(projects=[_project()])


def test_project_order_changes_the_key() -> None:
    """A PDF must preserve the requirement-ranked Projects section order."""
    a, b = _project("one"), _project("two")
    assert _key(projects=[a, b]) != _key(projects=[b, a])


def test_editing_the_prompt_invalidates_every_entry(monkeypatch) -> None:
    """Nobody has to remember to clear the cache after rewriting the prompt.

    §2.1 lives in that prompt. A rewrite of it is exactly the moment stale
    tailorings must stop being served.
    """
    from packages.llm.prompts import Prompt

    before = _key()
    monkeypatch.setattr(
        "packages.tailor.cache.TAILOR_SYSTEM",
        Prompt(
            name="tailor.system", version=3, text="different text entirely", task="tailor_resume"
        ),
    )
    assert _key() != before


@pytest.mark.parametrize(
    "setting, prompt",
    [
        ("tailor_summary", "TAILOR_SUMMARY_SYSTEM"),
        ("tailor_project_order", "TAILOR_PROJECT_ORDER_SYSTEM"),
    ],
)
def test_editing_an_optional_prompt_invalidates_only_what_it_wrote(
    monkeypatch, setting: str, prompt: str
) -> None:
    """The summary's and the project order's prompts, each only while it is on."""
    from packages.llm.prompts import Prompt

    edited = Prompt(name="edited", version=99, text="different text", task="tailor_resume")
    off = _key()
    monkeypatch.setattr(get_settings(), setting, True)
    on = _key()

    monkeypatch.setattr(f"packages.tailor.cache.{prompt}", edited)

    assert len({off, on, _key()}) == 3
    monkeypatch.setattr(get_settings(), setting, False)
    assert _key() == off


def test_a_posting_with_no_content_hash_is_not_cacheable() -> None:
    """None, not a key made up from something weaker.

    `content_hash` is what makes two postings the same posting. Substituting
    the URL or the title would let an edited description serve the old résumé.
    """
    assert _key(content_hash="") is None
    assert _key(content_hash="   ") is None
    assert _key(content_hash=None) is None


# --- the lookup ------------------------------------------------------------


async def _owner(session) -> tuple[Candidate, Resume]:
    suffix = uuid.uuid4().hex[:8]
    user = User(email=f"c-{suffix}@example.com")
    session.add(user)
    await session.flush()
    candidate = Candidate(user_id=user.id, name="Owner", email=f"c-{suffix}@example.com")
    session.add(candidate)
    await session.flush()
    resume = Resume(
        candidate_id=candidate.id, version=1, storage_ref=f"r/{suffix}", parsed_json=RESUME
    )
    session.add(resume)
    await session.flush()
    return candidate, resume


async def test_an_uncacheable_tailoring_is_never_looked_up(db_session) -> None:
    """A None key must not degrade into "match anything"."""
    candidate, _ = await _owner(db_session)

    assert await find_cached(db_session, candidate_id=candidate.id, key=None) is None


async def test_a_stored_key_is_found_again(db_session) -> None:
    candidate, _ = await _owner(db_session)
    tailored = Resume(
        candidate_id=candidate.id,
        version=2,
        storage_ref="r/tailored",
        parsed_json=RESUME,
        tailored_key="k1",
    )
    db_session.add(tailored)
    await db_session.flush()

    found = await find_cached(db_session, candidate_id=candidate.id, key="k1")

    assert found is not None and found.id == tailored.id


async def test_a_base_resume_is_never_served_as_a_tailoring(db_session) -> None:
    """Uploaded résumés carry a NULL key, and NULL matches nothing."""
    candidate, base = await _owner(db_session)

    assert base.tailored_key is None
    assert await find_cached(db_session, candidate_id=candidate.id, key="k1") is None


async def test_the_cache_does_not_reach_across_candidates(db_session) -> None:
    """Impossible by construction rather than by argument — see find_cached."""
    mine, _ = await _owner(db_session)
    theirs, _ = await _owner(db_session)
    db_session.add(
        Resume(
            candidate_id=theirs.id,
            version=2,
            storage_ref="r/theirs",
            parsed_json=RESUME,
            tailored_key="shared",
        )
    )
    await db_session.flush()

    assert await find_cached(db_session, candidate_id=mine.id, key="shared") is None


async def test_provider_failure_draft_is_not_cached_as_completed(db_session) -> None:
    from packages.core.storage import get_storage
    from packages.tailor.parse import ParsedResume
    from packages.tailor.publish import publish_tailored
    from packages.tailor.rewrite import BulletRewrite, TailorResult

    candidate, _ = await _owner(db_session)
    source = "Built backend services in Python."
    result = TailorResult(
        bullets=[
            BulletRewrite(
                original=source,
                tailored=source,
                rejected_reason="provider error: TimeoutError",
                provider_failed=True,
            )
        ],
        provider_failures=1,
    )
    published = await publish_tailored(
        db_session,
        candidate_id=candidate.id,
        parsed=ParsedResume(sections={"experience": [source]}, raw_lines=[source]),
        result=result,
        tailored_key="retry-after-provider-recovery",
    )

    assert published is not None
    assert get_storage().path_for(published.storage_ref).is_file()
    assert (
        await find_cached(
            db_session, candidate_id=candidate.id, key="retry-after-provider-recovery"
        )
        is None
    )


def test_modes_never_share_a_cache_key() -> None:
    """A targeted document must never be served as a rewrite document, and vice versa."""
    rewrite_key = _key(mode="rewrite")
    targeted_key = _key(mode="targeted")

    assert rewrite_key != targeted_key


def test_practice_row_changes_targeted_key_and_not_rewrite_key(monkeypatch) -> None:
    """Adding or modifying a practice row changes what targeted mode may write and has to
    invalidate what was written without it. The rewrite key must stay untouched.
    """
    from packages.tailor import practices

    rewrite_before = _key(mode="rewrite")
    targeted_before = _key(mode="targeted")

    # Mutate practices list
    monkeypatch.setattr(
        practices,
        "PRACTICES",
        (
            *practices.PRACTICES,
            practices.Practice(
                forms=frozenset({"event sourcing"}),
                tools=frozenset({"kafka"}),
                uses=frozenset({"stream", "streaming"}),
            ),
        ),
    )

    rewrite_after = _key(mode="rewrite")
    targeted_after = _key(mode="targeted")

    assert rewrite_after == rewrite_before, "Rewrite key changed when only practices changed!"
    assert targeted_after != targeted_before, (
        "Targeted key did not invalidate when practices changed!"
    )


def test_targeted_prompt_change_invalidates_targeted_key_only(monkeypatch) -> None:
    """Changing TAILOR_TARGETED_SYSTEM invalidates targeted key, not rewrite key."""
    from packages.llm.prompts import Prompt

    rewrite_before = _key(mode="rewrite")
    targeted_before = _key(mode="targeted")

    monkeypatch.setattr(
        "packages.tailor.cache.TAILOR_TARGETED_SYSTEM",
        Prompt(
            name="tailor.targeted.system",
            version=2,
            text="different prompt text",
            task="tailor_resume",
        ),
    )

    assert _key(mode="rewrite") == rewrite_before
    assert _key(mode="targeted") != targeted_before


def test_term_list_change_invalidates_targeted_key_only(monkeypatch) -> None:
    """A targeted document is written from `ats.requirement_terms`.

    The ordinary rewrite reads the posting through `keywords.analyze` and never
    sees that list, so its key is exactly what it was.
    """
    targeted = _key(mode="targeted")
    rewrite = _key(mode="rewrite")

    monkeypatch.setattr("packages.tailor.ats.TERMS_REVISION", "some-later-list")

    assert _key(mode="targeted") != targeted
    assert _key(mode="rewrite") == rewrite
