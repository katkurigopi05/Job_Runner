"""Owner careers-link edits through the API and verification worker."""

import asyncio
import json
import socket
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select

from packages.core.models import (
    Company,
    CompanyCareersCorrection,
    CompanyCrawlState,
    Posting,
    QueueTask,
)
from packages.core.queue import DEFAULT_MAX_ATTEMPTS, ClaimedTask, RetryPolicy, claim_task, enqueue
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import HostRateLimiter


@pytest.mark.asyncio
async def test_company_picker_and_atomic_submission(client, worker_session, monkeypatch):
    from apps.worker import careers_correction_job

    def unexpected_fetch(*args, **kwargs):
        pytest.fail("PATCH must not build a fetcher")

    monkeypatch.setattr(careers_correction_job, "build_fetcher", unexpected_fetch)
    active = "https://jobs.lever.co/acme"
    first = Company(name="Acme", domain="acme.com", careers_url=active)
    second = Company(name="Acme", domain="other.example")
    worker_session.add_all([first, second, Company(name="Other")])
    await worker_session.commit()

    page = await client.get("/companies", params={"q": "acme", "limit": 1})
    assert page.status_code == 200
    assert page.json()["next_offset"] == 1
    tail = await client.get("/companies", params={"q": "Acme", "offset": 1})
    assert tail.json()["next_offset"] is None
    assert [page.json()["items"][0]["id"], tail.json()["items"][0]["id"]] == sorted(
        [str(first.id), str(second.id)]
    )
    assert (await client.get("/companies/status")).status_code == 200

    path = f"/companies/{first.id}"
    assert (await client.get(path)).json()["correction"] is None
    assert (await client.get(f"/companies/{uuid.uuid4()}")).json()["error"]["code"] == "not_found"
    assert (await client.get("/companies/no-uuid")).json()["error"]["code"] == "invalid_request"
    assert (await client.get("/companies", params={"limit": 0})).status_code == 400

    endpoint = f"{path}/careers-url"
    for url in ("bad", "http://127.0.0.1/", "https://user:pass@example.com"):
        malformed = await client.patch(endpoint, json={"careers_url": url})
        assert malformed.status_code == 400
        assert malformed.json()["error"]["code"] == "invalid_request"
    same = await client.patch(endpoint, json={"careers_url": "https://JOBS.lever.co/acme"})
    assert same.status_code == 200
    assert same.json()["correction"] is None

    body = {"careers_url": "https://job-boards.greenhouse.io/acme"}
    accepted = await client.patch(endpoint, json=body)
    assert accepted.status_code == 202
    assert accepted.json()["careers_url"] == active
    correction = accepted.json()["correction"]
    assert correction["status"] == "pending"
    assert (await client.get(path)).json()["correction"] == correction
    assert (await client.patch(endpoint, json=body)).json()["correction"] == correction
    conflict = await client.patch(endpoint, json={"careers_url": "https://example.com"})
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "invalid_state"
    task = (await worker_session.scalars(select(QueueTask))).one()
    assert task.kind == "verify_careers_correction"
    assert task.payload_json["attempt_id"] == correction["id"]
    assert task.payload_json["company_id"] == str(first.id)


@pytest.mark.asyncio
async def test_remote_company_routes_refused():
    from apps.api.main import app

    transport = httpx.ASGITransport(app=app, client=("203.0.113.10", 55555))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as remote:
        for method, path in (
            ("GET", "/companies"),
            ("GET", f"/companies/{uuid.uuid4()}"),
            ("PATCH", f"/companies/{uuid.uuid4()}/careers-url"),
        ):
            response = await remote.request(method, path)
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_pending_and_queue_rollback_together(client, worker_session, monkeypatch):
    from apps.api.main import app
    from apps.api.routers import companies

    company = Company(name="Acme")
    worker_session.add(company)
    await worker_session.commit()
    enqueue = companies.enqueue

    async def interrupted(*args, **kwargs):
        await enqueue(*args, **kwargs)
        raise RuntimeError("fixture interrupted submission")

    monkeypatch.setattr(companies, "enqueue", interrupted)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as failing:
        response = await failing.patch(
            f"/companies/{company.id}/careers-url", json={"careers_url": "https://acme.com"}
        )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert (await client.get(f"/companies/{company.id}")).json()["correction"] is None
    assert await worker_session.scalar(select(func.count()).select_from(QueueTask)) == 0


ACTIVE = "https://jobs.lever.co/acme"
LEAD = "https://job-boards.greenhouse.io/acme"
BOARD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"


def fixture_fetcher(monkeypatch, handler):
    from apps.worker import careers_correction_job as job
    from packages.crawler import public_transport

    requests = []
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    limiter = HostRateLimiter(clock=lambda: now[0], sleeper=sleep)

    async def resolve(host, port, **kwargs):
        address = "127.0.0.1" if host == "private.example" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(
        public_transport,
        "asyncio",
        SimpleNamespace(get_running_loop=lambda: SimpleNamespace(getaddrinfo=resolve)),
    )

    def respond(request):
        assert request.url.host == "93.184.216.34"
        assert request.extensions["sni_hostname"] == request.headers["host"]
        host, path = request.headers["host"], request.url.path
        requests.append((host, path, now[0]))
        return handler(host, path)

    def transport():
        public = public_transport.PublicTransport()
        public.transport = httpx.MockTransport(respond)
        return public

    def fetcher(*, shared, **kwargs):
        assert shared
        return PoliteFetcher(rate_limiter=limiter, record_metrics=False, **kwargs)

    monkeypatch.setattr(job, "PublicTransport", transport)
    monkeypatch.setattr(job, "build_fetcher", fetcher)
    return requests, limiter


async def existing_company(session):
    company = Company(
        name="Acme",
        domain="acme.com",
        careers_url=ACTIVE,
        supplied_career_url="https://acme.com/imported",
        ats_type="lever",
        slug="acme",
        source_status="verified",
        source_verified_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_evidence={"method": "import"},
    )
    session.add(company)
    await session.flush()
    due = datetime(2027, 1, 1, tzinfo=UTC)
    session.add(CompanyCrawlState(company_id=company.id, next_due_at=due))
    session.add(Posting(company_id=company.id, url=f"{ACTIVE}/old", external_id="old"))
    await session.commit()
    return company, due


async def submit(client, company, url):
    response = await client.patch(f"/companies/{company.id}/careers-url", json={"careers_url": url})
    assert response.status_code == 202, response.text
    return response.json()["correction"]


async def deliver(session):
    from apps.worker.careers_correction_job import handle_verify_careers_correction

    task = (
        await session.scalars(
            select(QueueTask).where(QueueTask.kind == "verify_careers_correction")
        )
    ).one()
    claimed = ClaimedTask(task, False, None)
    await handle_verify_careers_correction(session, claimed)
    await session.commit()
    return claimed


@pytest.mark.parametrize("lead, job_count", [(LEAD, 0), ("https://acme.com/careers", 1)])
async def test_verified_board_promotes_once(client, worker_session, monkeypatch, lead, job_count):
    from apps.worker.careers_correction_job import handle_verify_careers_correction

    def respond(host, path):
        if path == "/robots.txt":
            return httpx.Response(404)
        if host == "acme.com":
            return httpx.Response(200, text=f'<a href="{LEAD}">Open roles</a>')
        if host == "job-boards.greenhouse.io":
            return httpx.Response(200, text="<title>Acme careers</title>")
        assert host == "boards-api.greenhouse.io"
        return httpx.Response(200, json={"jobs": [{"id": 1, "title": "Engineer"}] * job_count})

    requests, limiter = fixture_fetcher(monkeypatch, respond)
    company, _ = await existing_company(worker_session)
    attempt = await submit(client, company, lead)
    claimed = await deliver(worker_session)
    result = (await client.get(f"/companies/{company.id}")).json()
    assert result["careers_url"] == BOARD
    assert result["correction"]["status"] == "verified"
    assert result["correction"]["id"] == attempt["id"]
    await worker_session.refresh(company)
    assert company.source_evidence["open_jobs"] == job_count
    assert company.source_evidence["lead"] == lead
    assert company.source_verified_at > datetime(2026, 1, 1, tzinfo=UTC)
    assert company.ats_type == "greenhouse"
    assert company.slug == "acme"
    assert company.supplied_career_url == "https://acme.com/imported"
    assert (await worker_session.scalars(select(Posting))).one().external_id == "old"
    assert (
        await worker_session.scalars(
            select(CompanyCrawlState).where(CompanyCrawlState.company_id == company.id)
        )
    ).one().next_due_at is None
    assert limiter.delay_for("acme.com") == 5
    assert limiter.delay_for("boards-api.greenhouse.io") == 2

    count = len(requests)
    await handle_verify_careers_correction(worker_session, claimed)
    await worker_session.commit()
    assert len(requests) == count
    kinds = (await worker_session.scalars(select(QueueTask.kind))).all()
    assert kinds.count("crawl_company") == 1


@pytest.mark.parametrize(
    "case",
    [
        "robots",
        "dns",
        "redirect",
        "redirect_robots",
        "unrelated",
        "unlinked",
        "shape",
        "unsupported",
    ],
)
async def test_rejected_candidate_preserves_active_board(client, worker_session, monkeypatch, case):
    lead = {
        "dns": "https://private.example/careers",
        "shape": LEAD,
        "unrelated": "https://other.example/careers",
    }.get(case, "https://acme.com/careers")

    def respond(host, path):
        if path == "/robots.txt":
            if case == "robots" or (case == "redirect_robots" and host == "other.example"):
                return httpx.Response(200, text="User-agent: *\nDisallow: /careers\n")
            return httpx.Response(404)
        if case in ("redirect", "redirect_robots"):
            dest = "private.example" if case == "redirect" else "other.example"
            return httpx.Response(302, headers={"Location": f"https://{dest}/careers"})
        if case == "shape":
            return httpx.Response(200, text="No structured job board")
        if case == "unrelated":
            return (
                httpx.Response(
                    200, text='<a href="https://job-boards.greenhouse.io/other">Jobs</a>'
                )
                if host == "other.example"
                else httpx.Response(200, json={"jobs": []})
            )
        if case == "unlinked" and path != "/careers":
            pytest.fail("A guessed careers URL or the active board was requested")
        return httpx.Response(200, text="Careers with no supported listing")

    requests, _ = fixture_fetcher(monkeypatch, respond)
    company, due = await existing_company(worker_session)
    original = await submit(client, company, lead)
    await deliver(worker_session)
    result = (await client.get(f"/companies/{company.id}")).json()
    assert result["careers_url"] == ACTIVE
    assert result["correction"]["status"] == "failed"
    assert result["correction"]["error"]["code"] == "invalid_state"
    await worker_session.refresh(company)
    assert company.ats_type == "lever"
    assert company.source_evidence == {"method": "import"}
    assert (
        await worker_session.scalars(
            select(CompanyCrawlState).where(CompanyCrawlState.company_id == company.id)
        )
    ).one().next_due_at == due
    assert "crawl_company" not in (await worker_session.scalars(select(QueueTask.kind))).all()
    if case == "dns":
        assert not requests
    if case == "redirect_robots":
        assert ("other.example", "/robots.txt") in [(host, path) for host, path, _ in requests]
        assert ("other.example", "/careers") not in [(host, path) for host, path, _ in requests]
    again = await submit(client, company, "https://acme.com/new")
    assert again["id"] != original["id"]


async def test_crawl_delay_and_retry_after_defer_through_worker(
    client, worker_session, monkeypatch
):
    from apps.worker import run

    async def no_notification(*args):
        return None

    monkeypatch.setattr(run, "_notify", no_notification)

    def respond(host, path):
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 9\n")
        if path == "/careers":
            return httpx.Response(302, headers={"Location": "/jobs"})
        return httpx.Response(429, headers={"Retry-After": "60"})

    requests, limiter = fixture_fetcher(monkeypatch, respond)
    monkeypatch.setitem(
        run.RETRY_POLICIES, "verify_careers_correction", RetryPolicy(base_s=1, max_attempts=2)
    )
    company, due = await existing_company(worker_session)
    await submit(client, company, "https://acme.com/careers")
    company_id = company.id
    for attempt in (1, 2):
        claim = await claim_task(worker_session, worker_id="verification-test")
        assert claim is not None
        await worker_session.commit()
        await run._process(worker_session, claim)
        await worker_session.refresh(claim.task)
        if attempt == 1:
            assert claim.task.status == "pending"
            assert claim.task.run_after > datetime.now(UTC) + timedelta(seconds=50)
            # Advance the fake host clock as well as making the DB task due.
            limiter.reset()
            claim.task.run_after = datetime.now(UTC) - timedelta(seconds=1)
            await worker_session.commit()
        else:
            assert claim.task.status == "failed"
            correction = await worker_session.get(CompanyCareersCorrection, company_id)
            assert correction is not None and correction.error_code == "rate_limited"
    assert requests[:3] == [
        ("acme.com", "/robots.txt", 0.0),
        ("acme.com", "/careers", 0.0),
        ("acme.com", "/jobs", 9.0),
    ]
    assert (
        await worker_session.scalars(
            select(CompanyCrawlState).where(CompanyCrawlState.company_id == company_id)
        )
    ).one().next_due_at == due


async def test_parallel_submission_replays_same_attempt(client, worker_session):
    company, _ = await existing_company(worker_session)
    first, second = await asyncio.gather(
        submit(client, company, LEAD), submit(client, company, LEAD)
    )
    assert first == second
    assert await worker_session.scalar(select(func.count()).select_from(QueueTask)) == 1


@pytest.mark.parametrize("change", ["attempt", "board"])
async def test_stale_verification_does_not_overwrite_newer_state(
    client, worker_session, committing_sessionmaker, monkeypatch, change
):
    from apps.worker import careers_correction_job as job
    from packages.crawler.find_boards import Resolved

    company, due = await existing_company(worker_session)
    await submit(client, company, LEAD)
    newer = uuid.uuid4()

    async def resolved(*args):
        async with committing_sessionmaker() as other:
            current = await other.get(Company, company.id)
            if change == "attempt":
                correction = await other.get(CompanyCareersCorrection, company.id)
                correction.id = newer
                # PATCH commits every new attempt together with its task.
                await enqueue(
                    other,
                    "verify_careers_correction",
                    {"company_id": str(company.id), "attempt_id": str(newer)},
                )
            else:
                current.careers_url = "https://jobs.lever.co/newer"
                current.slug = "newer"
            await other.commit()
        return Resolved(company.name, "greenhouse", "acme", BOARD, 0), "fixture"

    monkeypatch.setattr(job, "_resolve", resolved)
    await deliver(worker_session)
    result = (await client.get(f"/companies/{company.id}")).json()
    if change == "attempt":
        assert result["careers_url"] == ACTIVE
        assert result["correction"]["id"] == str(newer)
        assert result["correction"]["status"] == "pending"
    else:
        assert result["careers_url"] == "https://jobs.lever.co/newer"
        assert result["correction"]["error"]["code"] == "invalid_state"
    kinds = (await worker_session.scalars(select(QueueTask.kind))).all()
    assert kinds == ["verify_careers_correction"] * (2 if change == "attempt" else 1)
    assert (
        await worker_session.scalars(
            select(CompanyCrawlState).where(CompanyCrawlState.company_id == company.id)
        )
    ).one().next_due_at == due


async def test_simultaneous_board_ownership_has_one_winner(
    client, worker_session, committing_sessionmaker, monkeypatch
):
    from apps.worker import careers_correction_job as job
    from packages.crawler.find_boards import Resolved

    company, due = await existing_company(worker_session)
    second = Company(
        name="Acme subsidiary",
        ats_type="lever",
        slug="acme-sub",
        careers_url="https://jobs.lever.co/acme-sub",
        source_status="verified",
    )
    worker_session.add(second)
    await worker_session.flush()
    worker_session.add(CompanyCrawlState(company_id=second.id, next_due_at=due))
    await worker_session.commit()
    await submit(client, company, LEAD)
    await submit(client, second, LEAD)
    ready = asyncio.Barrier(2)

    async def resolved(session, claimed, name, domain, lead):
        await ready.wait()
        return Resolved(name, "greenhouse", "acme", BOARD, 0), "fixture"

    monkeypatch.setattr(job, "_resolve", resolved)
    tasks = (await worker_session.scalars(select(QueueTask.id))).all()

    async def run_one(task_id):
        async with committing_sessionmaker() as session:
            task = await session.get(QueueTask, task_id)
            await job.handle_verify_careers_correction(session, ClaimedTask(task, False, None))
            await session.commit()

    await asyncio.wait_for(asyncio.gather(*(run_one(task_id) for task_id in tasks)), timeout=10)
    results = [(await client.get(f"/companies/{row.id}")).json() for row in (company, second)]
    assert sorted(result["correction"]["status"] for result in results) == ["failed", "verified"]
    loser = next(result for result in results if result["correction"]["status"] == "failed")
    assert loser["correction"]["error"]["code"] == "invalid_state"
    assert loser["careers_url"] in (ACTIVE, "https://jobs.lever.co/acme-sub")
    assert (
        await worker_session.scalar(
            select(func.count()).select_from(QueueTask).where(QueueTask.kind == "crawl_company")
        )
        == 1
    )


async def test_old_crawl_cannot_write_after_correction(
    client, worker_session, committing_sessionmaker, monkeypatch
):
    from apps.worker import careers_correction_job as job
    from apps.worker import crawl_company_job
    from packages.crawler.find_boards import Resolved

    company, _ = await existing_company(worker_session)
    await submit(client, company, LEAD)
    crawl = await enqueue(
        worker_session, "crawl_company", {"company_id": str(company.id), "force": True}
    )
    await worker_session.commit()

    async def resolved(*args):
        return Resolved(company.name, "greenhouse", "acme", BOARD, 0), "fixture"

    async def old_board(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        async with committing_sessionmaker() as other:
            await deliver(other)
        return httpx.Response(200, json=[{"id": "stale", "text": "Old role"}])

    monkeypatch.setattr(job, "_resolve", resolved)
    monkeypatch.setattr(
        crawl_company_job,
        "build_fetcher",
        lambda **kw: PoliteFetcher(transport=httpx.MockTransport(old_board), record_metrics=False),
    )
    await crawl_company_job.handle_crawl_company(worker_session, ClaimedTask(crawl, False, None))
    await worker_session.commit()
    await worker_session.refresh(company)
    assert company.careers_url == BOARD
    assert company.last_polled_at is None
    posting = (await worker_session.scalars(select(Posting))).one()
    assert posting.external_id == "old"
    assert posting.closed_at is None
    assert company.supplied_career_url == "https://acme.com/imported"


@pytest.mark.parametrize("host, floor", [("acme.com", 5), ("boards-api.greenhouse.io", 2)])
async def test_correction_fetcher_applies_host_floor(monkeypatch, host, floor):
    from apps.worker import careers_correction_job as job

    def respond(host, path):
        return httpx.Response(404 if path == "/robots.txt" else 200)

    requests, _ = fixture_fetcher(monkeypatch, respond)
    async with (
        job.PublicTransport() as transport,
        job.build_fetcher(shared=True, transport=transport, check_redirect_paths=True) as fetcher,
    ):
        await fetcher.fetch(f"https://{host}/board")
        await fetcher.fetch(f"https://{host}/board")
    assert [time for _, path, time in requests if path == "/board"] == [0, floor]


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_status", ["failed", "cancelled", "expired", None])
async def test_resubmit_when_verification_task_is_gone(client, worker_session, terminal_status):
    company, _ = await existing_company(worker_session)
    lead = "https://acme.com/careers"
    attempt = await submit(client, company, lead)
    queued = await worker_session.scalar(select(QueueTask))
    assert queued is not None
    if terminal_status is None:
        await worker_session.delete(queued)
    elif terminal_status == "expired":
        queued.status = "running"
        queued.attempts = DEFAULT_MAX_ATTEMPTS
        queued.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    else:
        queued.status = terminal_status
    await worker_session.commit()

    detail = await client.get(f"/companies/{company.id}")
    correction = detail.json()["correction"]
    assert correction["status"] == "failed"
    assert correction["id"] == attempt["id"]
    assert correction["error"]["code"] == "internal_error"
    assert (await submit(client, company, lead))["id"] != attempt["id"]


@pytest.mark.asyncio
async def test_careers_verification_cannot_be_cancelled(client, worker_session):
    company, _ = await existing_company(worker_session)
    attempt = await submit(client, company, "https://acme.com/careers")
    queued = await worker_session.scalar(select(QueueTask))
    assert queued is not None
    by_id = await client.post(f"/queue/tasks/{queued.id}/cancel")
    by_kind = await client.post("/queue/cancel", json={"kind": queued.kind})
    assert by_id.status_code == by_kind.status_code == 409
    detail = await client.get(f"/companies/{company.id}")
    assert detail.json()["correction"] == attempt


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "connection", "budget"])
@pytest.mark.parametrize("failed_path", ["/careers", "/jobs"])
async def test_temporary_careers_fetch_failure_retries(
    client, worker_session, monkeypatch, failure, failed_path
):
    from apps.worker import run
    from packages.crawler.budget import BudgetExhausted

    def respond(host, path):
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\n")
        if path != failed_path:
            return httpx.Response(200, text='<a href="/jobs">Jobs</a>')
        if failure == "timeout":
            raise httpx.ReadTimeout("fixture timeout")
        if failure == "connection":
            raise httpx.ConnectError("fixture connection error")
        raise BudgetExhausted("fixture budget exhausted")

    _, limiter = fixture_fetcher(monkeypatch, respond)
    monkeypatch.setitem(
        run.RETRY_POLICIES, "verify_careers_correction", RetryPolicy(base_s=1, max_attempts=2)
    )
    company, _ = await existing_company(worker_session)
    await submit(client, company, "https://acme.com/careers")
    # `_process` rolls back on failure, which expires every object in this session.
    company_id = company.id

    for expected in ("pending", "failed"):
        claim = await claim_task(worker_session, worker_id="verification-test")
        assert claim is not None
        await worker_session.commit()
        await run._process(worker_session, claim)
        await worker_session.refresh(claim.task)
        assert claim.task.status == expected
        detail = await client.get(f"/companies/{company_id}")
        correction = detail.json()["correction"]
        assert correction["status"] == expected
        if expected == "pending":
            limiter.reset()
            claim.task.run_after = datetime.now(UTC) - timedelta(seconds=1)
            await worker_session.commit()

    assert "temporarily unavailable" in correction["error"]["message"]


def test_public_address_rejects_nat64() -> None:
    from packages.core.careers import public_address

    assert not public_address("64:ff9b::7f00:1")
    assert public_address("2606:4700::1111")


FIXTURES = Path(__file__).parent / "fixtures"


def fixture_json(name):
    return json.loads((FIXTURES / name).read_text())


def oracle_envelope(**changes):
    envelope = fixture_json("oracle/camden-list.json")["items"][0]
    return {"items": [{**envelope, **changes}]}


@pytest.mark.parametrize(
    "vendor, fixture",
    [
        ("breezy", "breezy/gozem-list.json"),
        ("icims", "icims/aon-list.json"),
        ("icims", "icims/aon-multiple.json"),
        ("oracle", "oracle/camden-list.json"),
    ],
)
def test_real_listing_payload_is_credible(vendor, fixture):
    from apps.worker.careers_correction_job import _credible_listing

    assert _credible_listing(vendor, fixture_json(fixture))


@pytest.mark.parametrize(
    "vendor, payload",
    [
        ("breezy", []),
        ("icims", {"jobs": [], "totalCount": 0}),
        ("oracle", oracle_envelope(requisitionList=[], TotalJobsCount=0)),
    ],
)
def test_empty_listing_with_the_vendor_shape_is_credible(vendor, payload):
    from apps.worker.careers_correction_job import _credible_listing

    assert _credible_listing(vendor, payload)


@pytest.mark.parametrize(
    "vendor, payload",
    [
        ("breezy", None),
        ("breezy", {"error": "not found"}),
        ("breezy", ["job"]),
        ("breezy", [{"name": "No id"}]),
        ("breezy", [{"id": ""}]),
        ("icims", None),
        ("icims", []),
        ("icims", {"jobs": []}),
        ("icims", {"jobs": [], "totalCount": 12}),
        ("icims", {"jobs": [], "totalCount": False}),
        ("icims", {"jobs": None, "totalCount": 0}),
        ("icims", {"jobs": [{"title": "No data"}], "totalCount": 1}),
        ("icims", {"jobs": [{"data": {"title": "No id"}}], "totalCount": 1}),
        ("oracle", None),
        ("oracle", {"items": []}),
        ("oracle", {"items": ["envelope"]}),
        ("oracle", {"items": oracle_envelope()["items"] * 2}),
        ("oracle", oracle_envelope(requisitionList=None)),
        ("oracle", oracle_envelope(requisitionList=[])),
        ("oracle", oracle_envelope(requisitionList=[{"Title": "No id"}])),
        ("oracle", oracle_envelope(TotalJobsCount=None)),
        ("rippling", None),
        ("rippling", {"items": None}),
        ("rippling", {"items": ["job"], "totalItems": 1}),
        ("rippling", {"items": [], "totalItems": 3}),
        ("teamtailor", {"jobs": []}),
    ],
)
def test_malformed_listing_payload_is_not_credible(vendor, payload):
    from apps.worker.careers_correction_job import _credible_listing

    assert not _credible_listing(vendor, payload)


@pytest.mark.parametrize(
    "vendor, slug, lead, listing",
    [
        ("breezy", "gozem", "https://gozem.breezy.hr/", "breezy/gozem-list.json"),
        (
            "rippling",
            "branch",
            "https://ats.rippling.com/branch/jobs",
            "rippling/branch-page-0.html",
        ),
    ],
)
async def test_direct_board_lead_is_verified_from_its_listing(
    client, worker_session, monkeypatch, vendor, slug, lead, listing
):
    body = (FIXTURES / listing).read_text()

    def respond(host, path):
        if path == "/robots.txt":
            return httpx.Response(404)
        if path == "/json" or vendor == "rippling":
            return httpx.Response(200, text=body)
        return httpx.Response(200, text=f"<title>{slug.title()}</title>")

    fixture_fetcher(monkeypatch, respond)
    company, _ = await existing_company(worker_session)
    company.name, company.domain = slug.title(), f"{slug}.com"
    await worker_session.commit()
    await submit(client, company, lead)
    await deliver(worker_session)
    result = (await client.get(f"/companies/{company.id}")).json()
    assert result["correction"]["status"] == "verified", result["correction"]
    await worker_session.refresh(company)
    assert (company.ats_type, company.slug) == (vendor, slug)
    assert company.source_evidence["confirmed_by"] == "slug is the website's .com name"


@pytest.mark.parametrize(
    "listing, message",
    [
        ({"total": 0, "jobPostings": []}, "The board did not identify this company."),
        (None, "The proposed job board could not be verified."),
    ],
)
async def test_canonical_workday_lead_requires_a_listing(
    client, worker_session, monkeypatch, listing, message
):
    workday_host = "acme.wd1.myworkdayjobs.com"
    lead = f"https://{workday_host}/Careers"

    def respond(host, path):
        assert host == workday_host
        if path == "/robots.txt":
            return httpx.Response(404)
        if path == "/wday/cxs/acme/Careers/jobs" and listing is not None:
            return httpx.Response(200, json=listing)
        assert path in {"/Careers", "/wday/cxs/acme/Careers/jobs"}
        return httpx.Response(200, text="<title>Acme Careers</title>")

    fixture_fetcher(monkeypatch, respond)
    company, _ = await existing_company(worker_session)
    await submit(client, company, lead)
    await deliver(worker_session)
    result = (await client.get(f"/companies/{company.id}")).json()["correction"]
    assert result["status"] == "failed"
    assert message in result["error"]["message"]


@pytest.mark.parametrize("vendor", ["icims", "oracle"])
@pytest.mark.parametrize("total, status", [(0, "verified"), (3, "failed")])
async def test_empty_board_linked_from_company_site_needs_a_zero_total(
    client, worker_session, monkeypatch, vendor, total, status
):
    # Synthetic empty listings in the recorded vendors' shapes.
    oracle_board = "https://ehap.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX"
    page = {
        "icims": (FIXTURES / "icims/aon-page.html").read_text(),
        "oracle": f'<a href="{oracle_board}">Open roles</a>',
    }[vendor]
    listing = {
        "icims": {"jobs": [], "totalCount": total},
        "oracle": oracle_envelope(requisitionList=[], TotalJobsCount=total),
    }[vendor]

    def respond(host, path):
        if path == "/robots.txt":
            return httpx.Response(404)
        if path.startswith(("/api/jobs", "/hcmRestApi/")):
            return httpx.Response(200, json=listing)
        return httpx.Response(200, text=page)

    fixture_fetcher(monkeypatch, respond)
    company, _ = await existing_company(worker_session)
    await submit(client, company, "https://acme.com/careers")
    await deliver(worker_session)
    result = (await client.get(f"/companies/{company.id}")).json()
    assert result["correction"]["status"] == status, result["correction"]
    await worker_session.refresh(company)
    assert company.ats_type == (vendor if status == "verified" else "lever")
