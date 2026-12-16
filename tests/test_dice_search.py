import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import mcp
import mcp.client.streamable_http
import pytest
from fastapi import FastAPI
from mcp.types import CallToolResult, TextContent

from apps.api.errors import register_error_handlers
from apps.api.middleware import LocalhostOnlyMiddleware
from apps.api.routers.postings import router
from packages.matching import dice

POSTING = "https://www.dice.com/job-detail/sample"
JOB = {
    "id": "sample",
    "title": "Data Engineer",
    "companyName": "Example",
    "detailsPageUrl": POSTING,
    "jobLocation": {"displayName": "San Jose, CA"},
    "workplaceTypes": ["Hybrid"],
    "postedDate": "2026-12-14T00:00:00Z",
    "willingToSponsor": True,
    "summary": "Unused listing description",
}


@pytest.fixture
async def client():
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
    client, monkeypatch, meta_key, meta
):
    call = AsyncMock(
        return_value={
            "data": [
                JOB | {"applyUrl": "https://careers.example.com/apply"},
                JOB,
                JOB | {"id": "second", "applyUrl": "javascript:alert(1)"},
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
    response = await client.post(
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
            "workplace_types": ["Hybrid"],
            "employment_types": ["FULLTIME"],
            "posted_date": "SEVEN",
            "willing_to_sponsor": True,
            "page_number": 2,
            "jobs_per_page": 20,
        }
    )
    body = response.json()
    assert (body["page"], body["total"], body["has_more"]) == (2, 71, True)
    first, second = body["jobs"]
    assert first == {
        "id": "sample",
        "title": "Data Engineer",
        "company": "Example",
        "location": "San Jose, CA",
        "workplace_types": ["Hybrid"],
        "employment": None,
        "salary": None,
        "posted_date": "2026-12-14",
        "willing_to_sponsor": True,
        "posting_url": POSTING,
        "apply_url": "https://careers.example.com/apply",
    }
    assert second["id"] == "second"
    assert second["apply_url"] is None


@pytest.mark.parametrize("body", [{"keyword": "   "}, {"keyword": "data", "resume": "private"}])
async def test_invalid_dice_requests_do_not_contact_provider(client, monkeypatch, body):
    call = AsyncMock()
    monkeypatch.setattr(dice, "_call_search", call)
    response = await client.post("/postings/dice/search", json=body)
    assert response.status_code == 400
    call.assert_not_awaited()


async def test_dice_empty_results_and_sanitized_provider_error(client, monkeypatch):
    call = AsyncMock(return_value={"data": [], "metadata": {"totalPages": 0, "total": 0}})
    monkeypatch.setattr(dice, "_call_search", call)
    response = await client.post("/postings/dice/search", json={"keyword": "data"})
    assert response.status_code == 200
    assert response.json() == {"jobs": [], "page": 1, "total": 0, "has_more": False}
    call.assert_awaited_once_with({"keyword": "data", "jobs_per_page": 20, "page_number": 1})

    call.return_value = {"error": "internal provider details"}
    response = await client.post("/postings/dice/search", json={"keyword": "data"})
    assert response.status_code == 502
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
    async def transport(url):
        assert url == "https://mcp.dice.com/mcp"
        yield "read", "write"

    @asynccontextmanager
    async def client_session(read, write):
        assert (read, write) == ("read", "write")
        yield session

    monkeypatch.setattr(mcp.client.streamable_http, "streamable_http_client", transport)
    monkeypatch.setattr(mcp, "ClientSession", client_session)
    results = await dice.search(dice.DiceSearch(keyword="data"))
    assert [job.id for job in results.jobs] == ["sample"]
    session.initialize.assert_awaited_once()
    session.call_tool.assert_awaited_once_with(
        "search_jobs", arguments={"keyword": "data", "jobs_per_page": 20, "page_number": 1}
    )
