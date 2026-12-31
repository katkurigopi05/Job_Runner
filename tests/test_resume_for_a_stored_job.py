"""A job already stored here is never typed in again, and a captcha costs no résumé.

An application did not know which stored job it was for, and a captcha ended
the run before tailoring. So every job stopped by one reached the Finish page
with no title, no company and the base résumé.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from apps.worker import apply_job
from apps.worker import run as worker_run
from packages.core.job_link import saved_job
from packages.core.models import (
    Application,
    ApplicationEvent,
    Company,
    Match,
    Posting,
    Profile,
    Resume,
)
from packages.core.models_jobs import PostingCopy
from packages.tailor.publish import GroundingBlocked

FIXTURE = Path(__file__).parent / "fixtures" / "greenhouse_posting.html"
CAPTCHA = '<div class="g-recaptcha"></div>'
TEXT = "Requirements: Python and PostgreSQL."


@pytest.fixture
def _captcha_page(monkeypatch) -> list[str]:
    """The real pipeline and adapter, on a job page that carries a captcha."""
    body = FIXTURE.read_text() + CAPTCHA
    sent: list[str] = []

    async def _answer(route) -> None:  # noqa: ANN001
        if route.request.method != "GET":
            sent.append(route.request.method)
        await route.fulfill(status=200, content_type="text/html", body=body)

    @asynccontextmanager
    async def _page(ats: str, **kwargs):  # noqa: ANN003
        from apps.worker.browser import ephemeral_page

        async with ephemeral_page() as page:
            await page.route("**/*", lambda route: asyncio.ensure_future(_answer(route)))
            yield page

    monkeypatch.setattr(apply_job, "browser_page", _page)
    return sent


async def _stored(maker, **changes) -> tuple[uuid.UUID, str]:  # noqa: ANN001, ANN003
    mark = str(uuid.uuid4().int)[:9]
    async with maker() as session:
        company = Company(name="Zephyr Robotics", domain=f"{mark}.test")
        session.add(company)
        await session.flush()
        posting = Posting(
            company_id=company.id,
            url=f"https://boards.greenhouse.io/zephyr/jobs/{mark}",
            ats_type="greenhouse",
            external_id=mark,
            **{"title": "Data Engineer", "description_raw": TEXT, **changes},
        )
        session.add(posting)
        await session.commit()
        return posting.id, posting.url


async def _apply(client: AsyncClient, owner: dict[str, str], url: str) -> str:
    created = await client.post("/applications", json={**owner, "url": url})
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _with_bullets(maker, owner: dict[str, str]) -> None:  # noqa: ANN001
    """A base résumé with work to rewrite, which the shared one has not."""
    async with maker() as session:
        profile = await session.get(Profile, uuid.UUID(owner["profile_id"]))
        resume = await session.get(Resume, profile.base_resume_id)
        lines = [
            "Staff Engineer, Analytical Engines Ltd",
            "• Built Python services on PostgreSQL for the billing team.",
        ]
        parsed = dict(resume.parsed_json)
        resume.parsed_json = {
            **parsed,
            "sections": {**parsed["sections"], "experience": lines},
            "raw_lines": [*parsed["raw_lines"], *lines],
        }
        await session.commit()


async def _packet(client: AsyncClient, application_id: str) -> dict:
    answer = await client.get(f"/applications/{application_id}/packet")
    assert answer.status_code == 200, answer.text
    return answer.json()


async def test_a_captcha_still_leaves_a_resume_for_this_job(
    client, complete_candidate, committing_sessionmaker, _captcha_page
) -> None:
    await _with_bullets(committing_sessionmaker, complete_candidate)
    posting_id, url = await _stored(committing_sessionmaker)
    application_id = await _apply(client, complete_candidate, url)

    assert await worker_run.run_once(worker_id="captcha-worker") is True

    packet = await _packet(client, application_id)
    assert packet["status"] == "failed"
    assert packet["failure_reason"] == "manual_completion_required"
    assert packet["posting"]["title"] == "Data Engineer"
    assert packet["posting"]["company"] == "Zephyr Robotics"
    assert packet["posting"]["id"] == str(posting_id)
    assert packet["resume"]["is_tailored"] is True
    # The form was never touched (§2.5).
    assert _captcha_page == []
    assert packet["answers"] == []

    async with committing_sessionmaker() as session:
        resume = await session.get(Resume, uuid.UUID(packet["resume"]["resume_id"]))
        assert resume.tailored_for_posting_id == posting_id
        name = Path(resume.storage_ref).name
        assert name.startswith("Ada-Lovelace_Zephyr-Robotics_Data-Engineer_")
        kinds = await session.scalars(
            select(ApplicationEvent.type).where(
                ApplicationEvent.application_id == uuid.UUID(application_id)
            )
        )
        assert "resume_tailored" in set(kinds)
    download = await client.get(packet["resume"]["download_path"])
    assert name in download.headers["content-disposition"]


async def test_a_blocked_rewrite_leaves_the_base_resume(
    client, complete_candidate, committing_sessionmaker, _captcha_page, monkeypatch
) -> None:
    async def blocked(*args, **kwargs):  # noqa: ANN002, ANN003
        raise GroundingBlocked()

    monkeypatch.setattr(apply_job, "_tailor", blocked)
    _, url = await _stored(committing_sessionmaker)
    application_id = await _apply(client, complete_candidate, url)
    await worker_run.run_once(worker_id="captcha-worker")

    packet = await _packet(client, application_id)
    assert packet["failure_reason"] == "manual_completion_required"
    assert packet["resume"]["is_tailored"] is False


async def test_an_approved_run_keeps_the_document_it_was_approved_with(
    db_session, application, monkeypatch
) -> None:
    async def never(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("an approved document is not written again")

    monkeypatch.setattr(apply_job, "_tailor", never)
    review = {"owner_approved": True, "packet": {"form": "x"}, "resume_diff": {"changed": 2}}
    application.review_json = review
    await apply_job._prepare_for_hand(db_session, application, None, None)
    assert application.review_json == review


async def test_a_version_written_in_the_studio_is_the_one_to_upload(
    client, complete_candidate, committing_sessionmaker
) -> None:
    """Also for an application made before jobs were linked, which has no id."""
    posting_id, url = await _stored(committing_sessionmaker)
    application_id = await _apply(client, complete_candidate, url)
    async with committing_sessionmaker() as session:
        row = await session.get(Application, uuid.UUID(application_id))
        assert row.posting_id == posting_id
        row.posting_id = None
        await session.commit()
    assert (await _packet(client, application_id))["resume"]["is_tailored"] is False

    base = (await _packet(client, application_id))["resume"]["resume_id"]
    preview = await client.post(
        "/resumes/synthesize",
        json={**complete_candidate, "job_description": TEXT, "job_title": "Data Engineer"},
    )
    assert preview.status_code == 200, preview.text
    draft = preview.json()
    saved = await client.post(
        "/resumes/synthesize/save",
        json={
            **complete_candidate,
            "posting_id": str(posting_id),
            "base_resume_id": draft["base_resume_id"],
            "contact": draft["contact"],
            "sections": draft["sections"],
        },
    )
    assert saved.status_code == 201, saved.text
    version = saved.json()["resume"]["id"]

    packet = await _packet(client, application_id)
    assert packet["resume"]["resume_id"] == version != base
    assert packet["resume"]["is_tailored"] is True
    for kind, ending in (("file", ".pdf"), ("docx", ".docx"), ("latex", ".tex")):
        got = await client.get(f"/resumes/{version}/{kind}")
        header = got.headers["content-disposition"]
        assert "Ada-Lovelace_Zephyr-Robotics_Data-Engineer_" in header
        assert ending in header

    # Made the base, it is a starting point for every job again.
    await client.post(
        f"/resumes/{version}/set-base", params={"profile_id": complete_candidate["profile_id"]}
    )
    async with committing_sessionmaker() as session:
        resume = await session.get(Resume, uuid.UUID(version))
        assert resume.tailored_for_posting_id is None


async def test_the_saved_description_comes_with_its_company(
    client, committing_sessionmaker
) -> None:
    posting_id, _ = await _stored(committing_sessionmaker)
    answer = (await client.get(f"/postings/{posting_id}/description")).json()
    assert answer == {
        "posting_id": str(posting_id),
        "title": "Data Engineer",
        "company": "Zephyr Robotics",
        "description": TEXT,
    }


async def test_a_job_is_found_by_its_own_link_or_a_copys(committing_sessionmaker) -> None:
    posting_id, url = await _stored(committing_sessionmaker)
    copy_url = f"{url}-copy"
    now = datetime.now(UTC)
    async with committing_sessionmaker() as session:
        session.add(
            PostingCopy(
                posting_id=posting_id,
                external_id="copy-1",
                url=copy_url,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
        await session.commit()
        assert (await saved_job(session, url)).id == posting_id
        assert (await saved_job(session, copy_url)).id == posting_id
        assert (await saved_job(session, "https://elsewhere.test/1", posting_id)).id == posting_id
        assert await saved_job(session, "https://elsewhere.test/1") is None


async def test_a_job_is_looked_up_by_company_and_title_in_any_order(
    client, complete_candidate, committing_sessionmaker
) -> None:
    posting_id, _ = await _stored(committing_sessionmaker, location="San Jose, CA")
    closed_id, _ = await _stored(
        committing_sessionmaker, location="San Jose, CA", closed_at=datetime.now(UTC)
    )
    async with committing_sessionmaker() as session:
        session.add_all(
            Match(
                profile_id=uuid.UUID(complete_candidate["profile_id"]),
                posting_id=ident,
                score=0.8,
                reasons_json={},
            )
            for ident in (posting_id, closed_id)
        )
        await session.commit()

    async def found(words: str) -> list[dict]:
        answer = await client.get("/matches/find", params={"q": words})
        assert answer.status_code == 200, answer.text
        return answer.json()

    assert await found("engineer zephyr") == [
        {
            "posting_id": str(posting_id),
            "title": "Data Engineer",
            "company": "Zephyr Robotics",
            "location": "San Jose, CA",
            "has_description": True,
        }
    ]
    assert await found("zephyr plumber") == []
    # Typed, not a pattern: a percent sign matches only itself.
    assert await found("%") == []
    assert await found("   ") == []
