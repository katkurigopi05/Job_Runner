"""The owner adds a job by hand: `POST /postings/manual`."""

import socket
import uuid

import httpx
import pytest
from sqlalchemy import func, select

from apps.worker.rescore_job import handle_rescore
from packages.core.config import get_settings
from packages.core.models import Posting, PostingSourceRef, QueueTask
from packages.core.models_jobs import PostingCopy
from packages.core.queue import ClaimedTask

LINK = "https://careers.example.com/jobs/42"
JOB = {
    "title": "Data Engineer",
    "company": "Example",
    "location": "San Jose, CA",
    "url": LINK,
    "description": "Build data pipelines in Python and SQL.",
}


@pytest.fixture(autouse=True)
def _shipped_area(monkeypatch):
    """The suite pins the loose reading of the area; the owner runs the strict one."""
    monkeypatch.setenv("SEARCH_UNSTATED_LOCATION", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _add(client, **changes):
    response = await client.post("/postings/manual", json=JOB | changes)
    assert response.status_code == 200, response.text
    return response.json()


async def _count(maker, model) -> int:
    async with maker() as session:
        return await session.scalar(select(func.count()).select_from(model))


async def test_a_job_is_saved_scored_and_shown_in_the_feed(
    client, bare_candidate, committing_sessionmaker
):
    body = await _add(client)

    assert body["disposition"] == "created"
    assert body["in_search_area"] is True
    assert body["outside_reason"] is None
    posting_id = uuid.UUID(body["posting_id"])
    async with committing_sessionmaker() as session:
        posting = await session.get(Posting, posting_id)
        assert (posting.ats_type, posting.url, posting.title) == ("manual", LINK, JOB["title"])
        assert posting.location == JOB["location"]
        assert posting.description_raw == JOB["description"]
        assert (posting.country_code, posting.state_code) == ("US", "CA")
        ref = (await session.scalars(select(PostingSourceRef))).one()
        assert (ref.source, ref.posting_id, ref.company_name) == ("manual", posting_id, "Example")
        task = (await session.scalars(select(QueueTask))).one()
        assert task.kind == "rescore"
        await handle_rescore(session, ClaimedTask(task, False, None))
        await session.commit()

    feed = await client.get("/matches", params={"profile_id": bare_candidate["profile_id"]})
    assert [row["posting_id"] for row in feed.json()] == [str(posting_id)]


@pytest.mark.parametrize(
    ("changes", "disposition"),
    [
        ({"title": "Another title", "description": "Other text."}, "same_link"),
        ({"url": f"{LINK}/?utm_source=mail", "description": "Other text."}, "same_link"),
        (
            {
                "url": "https://jobs.example.org/9",
                "title": " DATA engineer ",
                "location": "san jose, ca",
                "description": "Build data\n\npipelines in  Python and SQL. ",
            },
            "same_text",
        ),
    ],
)
async def test_a_job_added_twice_returns_the_stored_one(
    client, committing_sessionmaker, changes, disposition
):
    first = await _add(client)

    again = await _add(client, **changes)

    assert again["disposition"] == disposition
    assert again["posting_id"] == first["posting_id"]
    assert again["title"] == JOB["title"]
    assert "already" in again["message"]
    assert await _count(committing_sessionmaker, Posting) == 1
    assert await _count(committing_sessionmaker, QueueTask) == 1


async def test_a_crawled_job_is_found_by_either_of_its_links(client, committing_sessionmaker):
    board = "https://boards.greenhouse.io/example/jobs/12345"
    async with committing_sessionmaker() as session:
        posting = Posting(url=board, title="ML Engineer", location="Remote, US")
        session.add(posting)
        await session.flush()
        session.add(PostingCopy(posting_id=posting.id, external_id="2", url=f"{board}6"))
        await session.commit()

    for url in (board, f"{board}6"):
        body = await _add(client, url=url)
        assert (body["disposition"], body["posting_id"]) == ("same_link", str(posting.id))


async def test_the_same_employer_job_at_another_address_is_not_stored_twice(
    client, committing_sessionmaker
):
    first = await _add(client, url="https://boards.greenhouse.io/example/jobs/12345")

    again = await _add(
        client,
        url="https://job-boards.greenhouse.io/example/jobs/12345?gh_src=x",
        description="Other text.",
    )

    assert (again["disposition"], again["posting_id"]) == ("same_link", first["posting_id"])


async def test_a_stored_job_that_closed_is_reported_as_closed(client, committing_sessionmaker):
    first = await _add(client)
    async with committing_sessionmaker() as session:
        posting = await session.get(Posting, uuid.UUID(first["posting_id"]))
        posting.closed_at = func.now()
        await session.commit()

    again = await _add(client)

    assert again["closed"] is True
    assert "closed" in again["message"]


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "ftp://example.com/job",
        "careers.example.com/jobs/42",
        "https://",
        "https://user:secret@example.com/job",
        "https://example.com/a job",
        "https://example.com:notaport/job",
        "http://localhost:8000/job",
        "http://127.0.0.1/job",
    ],
)
async def test_a_bad_link_is_refused(client, committing_sessionmaker, url):
    response = await client.post("/postings/manual", json=JOB | {"url": url})

    assert response.status_code == 400
    assert response.json()["error"]["message"].startswith("url: ")
    assert await _count(committing_sessionmaker, Posting) == 0


@pytest.mark.parametrize("field", list(JOB))
@pytest.mark.parametrize("value", [None, "", "  \n", "\x00"])
async def test_a_missing_field_is_refused(client, committing_sessionmaker, field, value):
    body = {key: text for key, text in JOB.items() if key != field}
    if value is not None:
        body = body | {field: value}

    response = await client.post("/postings/manual", json=body)

    assert response.status_code == 400
    assert response.json()["error"]["message"].startswith(f"{field}: ")
    assert await _count(committing_sessionmaker, Posting) == 0


@pytest.mark.parametrize(
    ("location", "why"),
    [
        ("Austin, TX", "on-site outside California"),
        ("London, UK", "outside the United States"),
        ("United States", "does not say remote"),
    ],
)
async def test_a_job_outside_the_area_is_stored_and_says_why_it_will_not_show(
    client, committing_sessionmaker, location, why
):
    body = await _add(client, location=location)

    assert body["disposition"] == "created"
    assert body["in_search_area"] is False
    assert why in body["outside_reason"]
    assert body["outside_reason"] in body["message"]
    assert await _count(committing_sessionmaker, Posting) == 1


async def test_no_request_leaves_the_machine(client, monkeypatch):
    looked_up: list[str] = []
    resolve = socket.getaddrinfo

    def record(host, *args, **kwargs):
        looked_up.append(str(host))
        return resolve(host, *args, **kwargs)

    async def refuse(*_args, **_kwargs):
        raise AssertionError("the pasted link was requested")

    monkeypatch.setattr(socket, "getaddrinfo", record)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)

    await _add(client)

    assert set(looked_up) <= {"localhost", "127.0.0.1", "::1"}
