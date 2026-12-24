"""A stored résumé is reused only when it is what this job would get today.

Two ways it was not:

- **Compare models, the rewrite side**, never asks for a summary or a project
  order, but keyed its document as if it had while those settings were on. An
  apply run then sent that document, unordered, as an ordered one.
- **A résumé the nightly run prepared** was reused without its key being
  compared, so one written under an older prompt was still the one sent.

What the owner edited, chose or approved is sent whatever the key says.

Offline. The provider is a stub and the PDFs are rendered for real.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
import structlog

from apps.worker import apply_job
from apps.worker.run import run_once
from packages.core.config import get_settings
from packages.core.models import Posting, Profile, Resume
from packages.tailor import batch, cache
from packages.tailor import compare as compare_mod
from packages.tailor.bullets import tailorable_bullets
from tests.test_application_approval import URL, employer  # noqa: F401 - a fixture
from tests.test_tailor_mode_callers import (  # noqa: F401 - `no_projects` is a fixture
    _application,
    _kept,
    _owner,
    _posting,
    _prepared,
    _routed,
    no_projects,
)
from tests.test_targeted_tailoring import LOADER, RESUME, Scripted

pytestmark = pytest.mark.asyncio

OUTDATED = "prepared_resume_outdated"


# --------------------------------------------------------------------------
# Compare models, the rewrite side
# --------------------------------------------------------------------------


async def _rewrite_side(session, base: Resume, posting: Posting):  # noqa: ANN001, ANN202
    _, bullets = tailorable_bullets(RESUME)
    return await compare_mod.tailor_with(
        session,
        provider_name="stub",
        resume=base,
        parsed=RESUME,
        bullets=bullets,
        posting_text=posting.description_raw or "",
        projects=[],
        content_hash=posting.content_hash,
        posting_id=posting.id,
    )


@pytest.mark.parametrize("setting", ["tailor_summary", "tailor_project_order"])
async def test_the_compared_rewrite_is_not_sent_as_one_that_was_asked_for_more(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
    setting: str,
) -> None:
    monkeypatch.setattr(get_settings(), setting, True)
    profile, base = await _owner(db_session)
    posting = await _posting(db_session)
    application = await _application(db_session, profile, posting)
    monkeypatch.setattr(compare_mod, "build_provider", lambda name: Scripted(LOADER))
    _routed(monkeypatch, Scripted(LOADER))

    compared = await _rewrite_side(db_session, base, posting)
    payload = await apply_job._tailor(db_session, application, profile, posting)

    assert compared.resume_id is not None
    assert payload is not None and "reused" not in payload
    assert application.tailored_resume_id != compared.resume_id


async def test_the_compared_rewrite_is_still_sent_when_nothing_more_is_asked(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
) -> None:
    profile, base = await _owner(db_session)
    posting = await _posting(db_session)
    application = await _application(db_session, profile, posting)
    monkeypatch.setattr(compare_mod, "build_provider", lambda name: Scripted(LOADER))
    _routed(monkeypatch, Scripted(LOADER))

    compared = await _rewrite_side(db_session, base, posting)
    payload = await apply_job._tailor(db_session, application, profile, posting)

    assert payload is not None and payload["reused"] is True
    assert application.tailored_resume_id == compared.resume_id


# --------------------------------------------------------------------------
# A résumé the nightly run prepared
# --------------------------------------------------------------------------


async def test_what_the_nightly_run_prepared_is_sent_without_asking_a_model(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
) -> None:
    """The batch's own key, not one built here: the two callers must agree."""
    profile, _ = await _owner(db_session)
    posting = await _posting(db_session)
    match = await _kept(db_session, profile, posting)
    application = await _application(db_session, profile, posting)
    await batch.run(db_session, Scripted(LOADER), profile_id=str(profile.id))
    provider = Scripted(LOADER)
    _routed(monkeypatch, provider)

    with structlog.testing.capture_logs() as logs:
        payload = await apply_job._tailor(db_session, application, profile, posting)

    assert match.tailored_resume_id is not None
    assert application.tailored_resume_id == match.tailored_resume_id
    assert payload is not None and payload["reused"] is True
    assert provider.calls == []
    assert OUTDATED not in [entry["event"] for entry in logs]


@pytest.mark.parametrize("change", ["prompt", "guard", "resume", "no_key", "no_hash"])
async def test_a_prepared_resume_this_job_would_not_get_today_is_tailored_again(
    db_session,
    monkeypatch,
    no_projects,  # noqa: F811
    change: str,
) -> None:
    profile, base = await _owner(db_session)
    posting = await _posting(db_session)
    application = await _application(db_session, profile, posting)
    prepared = await _prepared(
        db_session, profile, await _kept(db_session, profile, posting), mode=None, posting=posting
    )
    if change in {"no_key", "no_hash"}:
        prepared.tailored_key = None
    if change == "prompt":
        edited = replace(cache.TAILOR_SYSTEM, text=cache.TAILOR_SYSTEM.text + " Edited.")
        monkeypatch.setattr(cache, "TAILOR_SYSTEM", edited)
    elif change == "guard":
        monkeypatch.setattr(get_settings(), "tailor_fabrication_guard", False)
    elif change == "resume":
        newer = Resume(
            candidate_id=profile.candidate_id,
            version=3,
            storage_ref="resumes/newer/base.pdf",
            parsed_json=base.parsed_json,
        )
        db_session.add(newer)
        await db_session.flush()
        profile.base_resume_id = newer.id
    elif change == "no_hash":
        # Neither side has a key. Two unknowns are not a match.
        posting.content_hash = None
    await db_session.flush()
    provider = Scripted(LOADER)
    _routed(monkeypatch, provider)

    with structlog.testing.capture_logs() as logs:
        payload = await apply_job._tailor(db_session, application, profile, posting)

    assert payload is not None and "reused" not in payload
    assert provider.calls
    assert application.tailored_resume_id not in {None, prepared.id}
    (said,) = [entry for entry in logs if entry["event"] == OUTDATED]
    assert said == {"event": OUTDATED, "log_level": "info", "resume_id": str(prepared.id)}


# --------------------------------------------------------------------------
# What the owner decided
# --------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["owner_edit", "comparison"])
async def test_the_owners_own_resume_wins_over_an_outdated_prepared_one(
    db_session, monkeypatch, source: str
) -> None:
    """`resume_pinned` on the application records it. An edit has no key at all."""
    profile, _ = await _owner(db_session)
    posting = await _posting(db_session)
    application = await _application(db_session, profile, posting)
    await _prepared(db_session, profile, await _kept(db_session, profile, posting), mode=None)
    owners = Resume(
        candidate_id=profile.candidate_id,
        version=3,
        storage_ref="resumes/owners/edit.pdf",
        parsed_json=RESUME.model_dump(mode="json"),
    )
    db_session.add(owners)
    await db_session.flush()
    application.tailored_resume_id = owners.id
    application.review_json = {"resume_pinned": {"resume_id": str(owners.id), "source": source}}
    built = _routed(monkeypatch, Scripted(LOADER))

    payload = await apply_job._tailor(db_session, application, profile, posting)

    assert payload is not None and payload["owner_pinned"] == source
    assert application.tailored_resume_id == owners.id
    assert built == []


async def test_an_approved_resume_is_not_tailored_again(
    client,
    complete_candidate,
    employer,  # noqa: F811
    monkeypatch,
) -> None:
    """`owner_approved` with the reviewed packet records it. The resumed run
    uploads what is attached and never looks at a key."""
    runs: list[Profile] = []

    async def counted(session, application, profile, posting):  # noqa: ANN001, ANN202
        runs.append(profile)

    monkeypatch.setattr(apply_job, "_tailor", counted)
    created = await client.post("/applications", json={**complete_candidate, "url": URL})
    endpoint = f"/applications/{created.json()['id']}"
    assert await run_once(worker_id="reuse-eval")
    assert len(runs) == 1

    approved = await client.post(
        f"{endpoint}/review", json={"approve": True, "answers": {"why": "I like the work."}}
    )
    assert approved.status_code == 200, approved.text
    assert await run_once(worker_id="reuse-eval")

    assert (await client.get(endpoint)).json()["status"] == "submitted"
    assert len(runs) == 1
