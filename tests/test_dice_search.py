import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import mcp
import mcp.client.streamable_http
import pytest
from fastapi import FastAPI
from mcp.types import CallToolResult, TextContent
from sqlalchemy import func, select

from apps.api.errors import register_error_handlers
from apps.api.middleware import LocalhostOnlyMiddleware
from apps.api.routers.postings import router
from apps.worker import apply_job
from apps.worker.rescore_job import handle_rescore
from packages.core.models import Application, Company, Match, Posting, PostingSourceRef, QueueTask
from packages.core.posting_identity import employer_job_key
from packages.core.queue import ClaimedTask
from packages.crawler.crawl import _store
from packages.crawler.extract import ExtractedPosting
from packages.matching import dice

POSTING = "https://www.dice.com/job-detail/sample"
JOB = {
    "id": "sample",
    "title": "Data Engineer",
    "companyName": "Example",
    "detailsPageUrl": POSTING,
    "jobLocation": {"displayName": "San Jose, CA"},
    "workplaceTypes": ["Hybrid"],
    "postedDate": datetime.now(UTC).date().isoformat(),
    "employmentType": "FULLTIME",
    "willingToSponsor": True,
    "summary": "Unused listing description",
}


@pytest.fixture
async def preview_client():
    app = FastAPI()
    app.add_middleware(LocalhostOnlyMiddleware)
    app.include_router(router)
    register_error_handlers(app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        yield client


@pytest.mark.parametrize(
    ("meta_key", "meta"),
    [
        ("metadata", {"total": 71, "totalPages": 4, "totalJobCount": 100_000}),
        ("meta", {"totalResults": 71, "pageCount": 4}),
    ],
)
async def test_dice_search_sends_only_search_inputs_and_normalizes_page(
    preview_client, monkeypatch, meta_key, meta
):
    call = AsyncMock(
        return_value={
            "data": [
                JOB | {"applyUrl": "https://careers.example.com/apply"},
                JOB,
                JOB | {"id": "second", "applyUrl": "javascript:alert(1)"},
                JOB | {"id": "unknown", "employmentType": None},
                JOB | {"id": "ambiguous", "workplaceTypes": ["Remote", "Hybrid"]},
                JOB | {"id": "false", "willingToSponsor": False},
                JOB
                | {
                    "id": "wrong-host",
                    "detailsPageUrl": "https://dice.com.example.com/job-detail/sample",
                },
            ],
            meta_key: meta,
        }
    )
    monkeypatch.setattr(dice, "_call_search", call)
    response = await preview_client.post(
        "/postings/dice/search",
        json={
            "keyword": " data engineer ",
            "location": " San Jose, CA ",
            "workplace": "Hybrid",
            "employment": "FULLTIME",
            "posted_date": "SEVEN",
            "willing_to_sponsor": True,
            "page": 2,
        },
    )
    assert response.status_code == 200
    call.assert_awaited_once_with(
        {
            "keyword": "data engineer",
            "location": "San Jose, CA",
            "page_number": 2,
            "jobs_per_page": 20,
        }
    )
    body = response.json()
    assert (body["page"], body["total"], body["has_more"]) == (2, None, True)
    assert body["result_set_id"]
    assert body["expires_at"]
    first, second = body["jobs"]
    assert first == {
        "id": "sample",
        "title": "Data Engineer",
        "company": "Example",
        "location": "San Jose, CA",
        "workplace_types": ["Hybrid"],
        "employment": "FULLTIME",
        "salary": None,
        "posted_date": JOB["postedDate"],
        "willing_to_sponsor": True,
        "posting_url": POSTING,
        "apply_url": "https://careers.example.com/apply",
        "description": "Unused listing description",
    }
    assert second["id"] == "second"
    assert second["apply_url"] is None


@pytest.mark.parametrize("body", [{"keyword": "   "}, {"keyword": "data", "resume": "private"}])
async def test_invalid_dice_requests_do_not_contact_provider(preview_client, monkeypatch, body):
    call = AsyncMock()
    monkeypatch.setattr(dice, "_call_search", call)
    response = await preview_client.post("/postings/dice/search", json=body)
    assert response.status_code == 422
    call.assert_not_awaited()


async def test_dice_empty_results_and_sanitized_provider_error(preview_client, monkeypatch):
    call = AsyncMock(return_value={"data": [], "metadata": {"totalPages": 0, "total": 0}})
    monkeypatch.setattr(dice, "_call_search", call)
    response = await preview_client.post("/postings/dice/search", json={"keyword": "data"})
    assert response.status_code == 200
    body = response.json()
    assert (body["jobs"], body["page"], body["total"], body["has_more"]) == ([], 1, 0, False)
    assert body["result_set_id"] and body["expires_at"]
    call.assert_awaited_once_with({"keyword": "data", "jobs_per_page": 20, "page_number": 1})

    call.return_value = {"error": "internal provider details"}
    response = await preview_client.post("/postings/dice/search", json={"keyword": "data"})
    assert response.status_code == 503
    assert (
        response.json()["error"]["message"] == "Dice search is unavailable. Try again in a moment."
    )


@pytest.mark.parametrize("structured", [True, False])
async def test_dice_mcp_search_uses_official_endpoint_and_fixed_tool(monkeypatch, structured):
    payload = {"data": [JOB]}
    session = AsyncMock()
    session.call_tool.return_value = (
        CallToolResult(content=[], structuredContent=payload)
        if structured
        else CallToolResult(content=[TextContent(type="text", text=json.dumps(payload))])
    )

    @asynccontextmanager
    async def transport(url, *, http_client):
        assert not http_client.follow_redirects
        assert url == "https://mcp.dice.com/mcp"
        yield "read", "write"

    @asynccontextmanager
    async def client_session(read, write):
        assert (read, write) == ("read", "write")
        yield session

    monkeypatch.setattr(dice, "_search_after", 0)
    monkeypatch.setattr(mcp.client.streamable_http, "streamable_http_client", transport)
    monkeypatch.setattr(mcp, "ClientSession", client_session)
    results = await dice.search(dice.DiceSearch(keyword="data"))
    assert [job.id for job in results.jobs] == ["sample"]
    session.initialize.assert_awaited_once()
    session.call_tool.assert_awaited_once_with(
        "search_jobs", arguments={"keyword": "data", "jobs_per_page": 20, "page_number": 1}
    )


async def test_a_failed_search_logs_the_kind_of_error_and_never_its_text(monkeypatch, capsys):
    async def broken(_arguments):
        raise ExceptionGroup("secret query", [TimeoutError("secret"), ValueError("secret")])

    monkeypatch.setattr(dice, "_search_after", 0)
    monkeypatch.setattr(dice, "_search_failures", 0)
    monkeypatch.setattr(dice, "_mcp_search", broken)

    with pytest.raises(dice.DiceUnavailable):
        await dice.search(dice.DiceSearch(keyword="secret keyword"))

    out = capsys.readouterr().out
    assert "dice_search_failed" in out and "TimeoutError" in out and "ValueError" in out
    assert "secret" not in out


@pytest.mark.parametrize("mode", ["selection", "search"])
async def test_dice_import_persists_scores_and_blocks_application(
    client, bare_candidate, committing_sessionmaker, monkeypatch, mode
):
    apply = "https://boards.greenhouse.io/example/jobs/12345"
    provider = AsyncMock(return_value={"data": [JOB | {"applyUrl": apply}]})
    monkeypatch.setattr(dice, "_call_search", provider)
    if mode == "selection":
        preview = await client.post("/postings/dice/search", json={"keyword": "data"})
        body = {
            "mode": "selection",
            "result_set_id": preview.json()["result_set_id"],
            "dice_ids": ["sample"],
        }
        provider.reset_mock()
    else:
        body = {"mode": "search", "search": {"keyword": "data", "page": 1}}

    response = await client.post("/postings/dice/import", json=body)
    assert response.status_code == 200, response.text
    imported = response.json()
    assert imported["created"] == 1
    posting_id = uuid.UUID(imported["jobs"][0]["posting_id"])
    if mode == "selection":
        provider.assert_not_awaited()
    else:
        provider.assert_awaited_once_with(
            {"keyword": "data", "jobs_per_page": 20, "page_number": 1}
        )

    async with committing_sessionmaker() as session:
        posting = await session.get(Posting, posting_id)
        assert posting.ats_type == "dice"
        assert posting.willing_to_sponsor is True
        assert posting.work_arrangement == "hybrid"
        assert posting.employment_type == "full_time"
        assert posting.description_raw == "Unused listing description"
        ref = await session.get(PostingSourceRef, ("dice", "sample"))
        assert ref.posting_id == posting_id and ref.detail_url == POSTING
        task = (await session.scalars(select(QueueTask).where(QueueTask.kind == "rescore"))).one()
        await handle_rescore(session, ClaimedTask(task, False, None))
        await session.commit()

    response = await client.get(
        "/matches",
        params={"source": "dice", "profile_id": bare_candidate["profile_id"], "us_only": False},
    )
    assert response.status_code == 200, response.text
    assert [(row["posting_id"], row["ats_type"]) for row in response.json()] == [
        (str(posting_id), "dice")
    ]
    matching = {
        "source": "dice",
        "work_arrangement": "hybrid",
        "employment_type": "full_time",
        "us_only": False,
    }
    response = await client.get("/matches", params=matching)
    assert [row["posting_id"] for row in response.json()] == [str(posting_id)]
    response = await client.get("/matches", params=matching | {"work_arrangement": "remote"})
    assert response.json() == []

    replay = await client.post("/postings/dice/import", json=body)
    assert replay.json()["already_imported"] == 1
    assert replay.json()["jobs"][0]["posting_id"] == str(posting_id)
    for url in (POSTING, "https://job-boards.greenhouse.io/example/jobs/12345?utm_source=dice"):
        response = await client.post("/applications", json=bare_candidate | {"url": url})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "invalid_state"

    async with committing_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(Match)) == 1
        assert await session.scalar(select(func.count()).select_from(QueueTask)) == 1

        application = Application(
            candidate_id=uuid.UUID(bare_candidate["candidate_id"]),
            profile_id=uuid.UUID(bare_candidate["profile_id"]),
            posting_id=posting_id,
            url=apply,
            status="queued",
        )
        session.add(application)
        await session.flush()
        task = QueueTask(kind="apply", payload_json={"application_id": str(application.id)})
        adapter = AsyncMock(side_effect=AssertionError("Dice reached the application adapter"))
        monkeypatch.setattr(apply_job, "adapter_for", adapter)
        await apply_job.handle_apply(session, ClaimedTask(task, True, "test"))
        assert application.status == "failed"
        assert application.failure_reason == "manual_completion_required"
        adapter.assert_not_called()


async def test_dice_selection_validation_empty_and_throttle(client, monkeypatch):
    provider = AsyncMock(return_value={"data": [JOB]})
    monkeypatch.setattr(dice, "_call_search", provider)
    monkeypatch.setattr(dice, "result_cache", dice.DiceResultCache(ttl_seconds=0))
    preview = await client.post("/postings/dice/search", json={"keyword": "data"})
    body = {
        "mode": "selection",
        "result_set_id": preview.json()["result_set_id"],
        "dice_ids": ["sample"],
    }
    provider.reset_mock()
    response = await client.post("/postings/dice/import", json=body)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    for invalid in (
        body | {"dice_ids": ["sample", "sample"]},
        body | {"job": JOB},
        {"mode": "search", "search": {"keyword": "data"}},
    ):
        response = await client.post("/postings/dice/import", json=invalid)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_request"
    monkeypatch.setattr(dice, "result_cache", dice.DiceResultCache())
    preview = await client.post("/postings/dice/search", json={"keyword": "data"})
    provider.reset_mock()
    response = await client.post(
        "/postings/dice/import",
        json=body
        | {
            "result_set_id": preview.json()["result_set_id"],
            "dice_ids": ["another"],
        },
    )
    assert response.status_code == 422
    response = await client.post(
        "/postings/dice/import", json=body, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    provider.assert_not_awaited()

    page = {"mode": "search", "search": {"keyword": "data", "page": 1}}
    provider.return_value = {"data": []}
    response = await client.post("/postings/dice/import", json=page)
    assert response.json() == {
        "jobs": [],
        "created": 0,
        "already_imported": 0,
        "matched_existing": 0,
    }
    provider.side_effect = dice.DiceRateLimited(24)
    response = await client.post("/postings/dice/import", json=page)
    assert response.status_code == 429 and response.headers["Retry-After"] == "24"
    assert response.json()["error"]["code"] == "rate_limited"


@pytest.mark.parametrize("crawler_first", [True, False])
async def test_dice_and_crawler_share_exact_identity(
    client, committing_sessionmaker, monkeypatch, crawler_first
):
    employer_url = "https://boards.greenhouse.io/example/jobs/12345"
    shared_job = JOB | {"applyUrl": employer_url + "?gh_src=dice"}
    provider = AsyncMock(return_value={"data": [shared_job]})
    monkeypatch.setattr(dice, "_call_search", provider)
    body = {"mode": "search", "search": {"keyword": "data", "page": 1}}

    async def crawl():
        async with committing_sessionmaker() as session:
            company = Company(name="Example", ats_type="greenhouse")
            session.add(company)
            await session.flush()
            await _store(
                session,
                company,
                [
                    ExtractedPosting(
                        external_id="12345",
                        url=employer_url,
                        ats_type="greenhouse",
                        title=JOB["title"],
                        location=JOB["jobLocation"]["displayName"],
                        description_raw="Current official description",
                        content_hash="f" * 64,
                    )
                ],
            )
            await session.commit()

    if crawler_first:
        await crawl()
    response = await client.post("/postings/dice/import", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["matched_existing" if crawler_first else "created"] == 1
    if not crawler_first:
        await crawl()
    async with committing_sessionmaker() as session:
        posting = (await session.scalars(select(Posting))).one()
        assert str(posting.id) == response.json()["jobs"][0]["posting_id"]
        assert posting.ats_type == ("greenhouse" if crawler_first else "dice")
        assert posting.description_raw == "Current official description"
        assert await session.scalar(select(func.count()).select_from(QueueTask)) == (
            not crawler_first
        )


@pytest.mark.parametrize("dice_first", [True, False])
async def test_dice_merges_once_when_two_companies_list_the_same_job(
    client, committing_sessionmaker, monkeypatch, dice_first
):
    employer_url = "https://boards.greenhouse.io/example/jobs/12345"
    shared_job = JOB | {"applyUrl": employer_url}
    monkeypatch.setattr(dice, "_call_search", AsyncMock(return_value={"data": [shared_job]}))
    body = {"mode": "search", "search": {"keyword": "data", "page": 1}}
    async with committing_sessionmaker() as session:
        companies = [Company(name=name, ats_type="greenhouse") for name in ("Example", "Globex")]
        session.add_all(companies)
        await session.commit()
        company_ids = [company.id for company in companies]

    async def crawl(company_id: uuid.UUID) -> int:
        async with committing_sessionmaker() as session:
            result = await _store(
                session,
                await session.get_one(Company, company_id),
                [
                    ExtractedPosting(
                        external_id="12345",
                        url=employer_url,
                        ats_type="greenhouse",
                        title=JOB["title"],
                        content_hash="f" * 64,
                    )
                ],
            )
            await session.commit()
            return len(result.new)

    if dice_first:
        assert (await client.post("/postings/dice/import", json=body)).json()["created"] == 1
    await crawl(company_ids[0])
    assert await crawl(company_ids[1]) == 1
    # A repeat crawl of either company adds nothing.
    assert [await crawl(company_id) for company_id in company_ids] == [0, 0]
    response = (await client.post("/postings/dice/import", json=body)).json()

    assert response["already_imported" if dice_first else "matched_existing"] == 1
    async with committing_sessionmaker() as session:
        postings = (await session.scalars(select(Posting))).all()
        assert {posting.company_id for posting in postings} == set(company_ids)
        assert len(postings) == 2
        keyed = [posting for posting in postings if posting.employer_job_key is not None]
        assert [posting.company_id for posting in keyed] == [company_ids[0]]
        assert response["jobs"][0]["posting_id"] == str(keyed[0].id)


async def test_dice_overlapping_imports_and_collision(client, committing_sessionmaker, monkeypatch):
    employer = "https://jobs.lever.co/example/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    key = employer_job_key(employer)
    assert key != employer_job_key(employer + "?job_id=different")
    assert employer_job_key("https://jobs.lever.co/example") is None
    oldest = uuid.UUID(int=1)
    async with committing_sessionmaker() as session:
        session.add_all(
            [
                Posting(id=oldest, url=employer, employer_job_collision_key=key),
                Posting(id=uuid.UUID(int=2), url=employer, employer_job_collision_key=key),
            ]
        )
        await session.commit()
    provider = AsyncMock(
        return_value={
            "data": [
                JOB | {"applyUrl": employer},
                JOB | {"id": "one", "detailsPageUrl": "https://www.dice.com/job-detail/one"},
                JOB
                | {
                    "id": "two",
                    "detailsPageUrl": "https://www.dice.com/job-detail/two",
                    "applyUrl": "https://jobs.lever.co/example",
                },
            ]
        }
    )
    monkeypatch.setattr(dice, "_call_search", provider)
    body = {"mode": "search", "search": {"keyword": "data", "page": 1}}
    first, second = await asyncio.gather(
        *[client.post("/postings/dice/import", json=body) for _ in range(2)]
    )
    assert first.status_code == second.status_code == 200
    results = [response.json() for response in (first, second)]
    assert sorted(result["created"] for result in results) == [0, 2]
    assert sorted(result["already_imported"] for result in results) == [0, 3]
    assert {result["jobs"][0]["posting_id"] for result in results} == {str(oldest)}
    async with committing_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(Posting)) == 4
        assert await session.scalar(select(func.count()).select_from(QueueTask)) == 2


async def test_dice_failed_scoring_enqueue_rolls_back_whole_import(
    client, committing_sessionmaker, monkeypatch
):
    from packages.matching import dice_import

    monkeypatch.setattr(
        dice,
        "_call_search",
        AsyncMock(
            return_value={
                "data": [
                    JOB,
                    JOB | {"id": "next", "detailsPageUrl": "https://www.dice.com/job-detail/next"},
                ]
            }
        ),
    )
    original = dice_import.enqueue
    calls = 0

    async def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("queue write failed")
        return await original(*args, **kwargs)

    monkeypatch.setattr(dice_import, "enqueue", fail_second)
    with pytest.raises(RuntimeError, match="queue write failed"):
        await client.post(
            "/postings/dice/import",
            json={"mode": "search", "search": {"keyword": "data", "page": 1}},
        )
    async with committing_sessionmaker() as session:
        for model in (Posting, PostingSourceRef, QueueTask):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


async def test_dice_respects_provider_retry_after_without_second_request(monkeypatch):
    import httpx2

    request = httpx2.Request("POST", dice.DICE_MCP)
    response = httpx2.Response(429, headers={"Retry-After": "42"}, request=request)
    transport = AsyncMock(
        side_effect=ExceptionGroup(
            "transport",
            [
                httpx2.HTTPStatusError("provider response", request=request, response=response),
            ],
        )
    )
    monkeypatch.setattr(dice, "_mcp_search", transport)
    monkeypatch.setattr(dice, "_search_after", 0)
    monkeypatch.setattr(dice, "_search_failures", 0)
    for _ in range(2):
        with pytest.raises(dice.DiceRateLimited) as failure:
            await dice.search(dice.DiceSearch(keyword="data"))
        assert failure.value.retry_after == 42
    transport.assert_awaited_once()


async def test_mcp_dice_source_and_application_use_the_same_api(client, monkeypatch):
    from apps.mcp import server as mcp_server

    calls = []

    async def call(method, path, **kwargs):
        calls.append((method, path, kwargs))
        response = await client.request(method, path, **kwargs)
        return response.json()

    monkeypatch.setattr(mcp_server, "_call", call)
    result = await mcp_server.my_matches(source="dice", work_arrangement="remote")
    assert result["matches"] == []
    assert calls[-1][2]["params"]["source"] == "dice"
    assert calls[-1][2]["params"]["work_arrangement"] == "remote"
    result = await mcp_server.apply_to_url(str(uuid.uuid4()), str(uuid.uuid4()), POSTING)
    assert result["error"]["code"] == "invalid_state"


async def test_dice_unknown_and_conflicting_values_do_not_qualify_for_feed_filters(
    client, bare_candidate, committing_sessionmaker, monkeypatch
):
    monkeypatch.setattr(
        dice,
        "_call_search",
        AsyncMock(
            return_value={
                "data": [
                    JOB
                    | {
                        "workplaceTypes": ["Remote", "Hybrid"],
                        "employmentType": "THIRD_PARTY",
                        "willingToSponsor": False,
                    },
                    JOB
                    | {
                        "id": "unknown",
                        "detailsPageUrl": "https://www.dice.com/job-detail/unknown",
                        "workplaceTypes": None,
                        "employmentType": None,
                        "willingToSponsor": None,
                        "summary": None,
                    },
                ]
            }
        ),
    )
    response = await client.post(
        "/postings/dice/import",
        json={"mode": "search", "search": {"keyword": "data", "page": 1}},
    )
    assert response.json()["created"] == 2
    async with committing_sessionmaker() as session:
        rows = {row.external_id: row for row in await session.scalars(select(Posting))}
        assert rows["sample"].willing_to_sponsor is False
        assert rows["unknown"].willing_to_sponsor is None
        assert rows["unknown"].description_raw is None
        assert all(
            row.work_arrangement is None and row.employment_type is None for row in rows.values()
        )
        for task in await session.scalars(select(QueueTask)):
            await handle_rescore(session, ClaimedTask(task, False, None))
        await session.commit()

    params = {"source": "dice", "profile_id": bare_candidate["profile_id"], "us_only": False}
    response = await client.get("/matches", params=params)
    assert len(response.json()) == 2
    assert {row["eligibility"]["sponsorship"] for row in response.json()} == {
        "unavailable",
        "unstated",
    }
    for predicate in (
        {"work_arrangement": "remote"},
        {"employment_type": "full_time"},
        {"sponsorship": "available", "include_unknown_sponsorship": True},
    ):
        response = await client.get("/matches", params=params | predicate)
        assert response.json() == []


async def test_dice_matches_existing_canonical_detail_url(
    client, committing_sessionmaker, monkeypatch
):
    async with committing_sessionmaker() as session:
        company = Company(name="Example", ats_type="jsonld")
        session.add(company)
        await session.flush()
        await _store(
            session,
            company,
            [
                ExtractedPosting(
                    external_id="original",
                    url="https://dice.com/job-detail/sample/?utm_source=fixture",
                    ats_type="jsonld",
                    title="Original listing",
                )
            ],
        )
        existing = (await session.scalars(select(Posting))).one()
        await session.commit()

    monkeypatch.setattr(dice, "_call_search", AsyncMock(return_value={"data": [JOB]}))
    response = await client.post(
        "/postings/dice/import",
        json={"mode": "search", "search": {"keyword": "data", "page": 1}},
    )
    assert response.json()["matched_existing"] == 1
    assert response.json()["jobs"][0]["posting_id"] == str(existing.id)
    async with committing_sessionmaker() as session:
        posting = (await session.scalars(select(Posting))).one()
        assert posting.ats_type == "jsonld"
        assert await session.scalar(select(func.count()).select_from(QueueTask)) == 0
