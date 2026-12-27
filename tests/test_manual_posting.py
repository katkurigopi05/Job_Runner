"""The owner adds a job by hand: `POST /postings/manual`."""

import socket
import uuid

import httpx
import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.dialects import postgresql

from apps.worker.rescore_job import handle_rescore
from packages.core.config import get_settings
from packages.core.models import Company, Match, Posting, PostingSourceRef, QueueTask
from packages.core.models_jobs import PostingCopy
from packages.core.posting_identity import link_key
from packages.core.queue import ClaimedTask
from packages.crawler.crawl import _store
from packages.crawler.extract import ExtractedPosting
from packages.matching.manual_import import same_host_links
from packages.matching.versions import PASTED_TEXT_KEY, history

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
        posting = Posting(
            url=board, title="ML Engineer", location="Remote, US", description_raw="Text."
        )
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


async def _score(maker) -> None:
    async with maker() as session:
        task = (await session.scalars(select(QueueTask).where(QueueTask.kind == "rescore"))).one()
        await handle_rescore(session, ClaimedTask(task, False, None))
        await session.commit()


async def test_the_crawler_takes_over_a_hand_added_job_on_the_employers_board(
    client, bare_candidate, committing_sessionmaker
):
    board = "https://boards.greenhouse.io/example/jobs/12345"
    added = await _add(client, url=f"{board}?gh_src=mail", company="Typed Name")
    posting_id = uuid.UUID(added["posting_id"])
    await _score(committing_sessionmaker)
    async with committing_sessionmaker() as session:
        match_id = (await session.scalars(select(Match.id))).one()
        company = Company(name="Example Board", ats_type="greenhouse")
        session.add(company)
        await session.flush()
        listing = ExtractedPosting(
            external_id="12345",
            url=board,
            ats_type="greenhouse",
            title=JOB["title"],
            location=JOB["location"],
            description_raw="The employer's current description.",
            content_hash="f" * 64,
        )
        for _ in range(2):  # a repeat crawl adds nothing either
            await _store(session, company, [listing])
        await session.commit()
        company_id = company.id

    async with committing_sessionmaker() as session:
        posting = (await session.scalars(select(Posting))).one()
        assert (posting.id, posting.company_id) == (posting_id, company_id)
        assert (posting.external_id, posting.url) == ("12345", board)
        assert posting.description_raw == "The employer's current description."
        assert (await session.scalars(select(Match.id))).one() == match_id
    history = (await client.get(f"/postings/{posting_id}/history")).json()
    assert history["company"] == "Typed Name"


async def test_the_card_and_the_jobs_page_show_the_typed_company(
    client, bare_candidate, committing_sessionmaker
):
    added = await _add(client, company="Typed Name")
    await _score(committing_sessionmaker)

    card = (await client.get("/matches")).json()[0]
    history = (await client.get(f"/postings/{added['posting_id']}/history")).json()

    assert card["posting_id"] == added["posting_id"]
    assert (card["company"], history["company"]) == ("Typed Name", "Typed Name")


async def test_a_job_nobody_typed_in_names_no_typed_company(client, committing_sessionmaker):
    async with committing_sessionmaker() as session:
        posting = Posting(url="https://careers.example.com/jobs/7", title="ML Engineer")
        session.add(posting)
        await session.commit()

    history = (await client.get(f"/postings/{posting.id}/history")).json()

    assert history["company"] is None


# -- the crawler finds the job by its link, on any board -----------------------

BOARD_LINK = "https://example.wd5.myworkdayjobs.com/Careers/job/San-Jose/Engineer_R701"


def _listed(external_id: str, url: str, **changes) -> ExtractedPosting:
    item = {
        "external_id": external_id,
        "url": url,
        "ats_type": "workday",
        "title": JOB["title"],
        "location": JOB["location"],
        "description_raw": f"The employer's text for {external_id}.",
        "content_hash": external_id.rjust(64, "f"),
    }
    return ExtractedPosting(**(item | changes))


async def _crawl(maker, name: str, *listings: ExtractedPosting) -> uuid.UUID:
    async with maker() as session:
        company = await session.scalar(select(Company).where(Company.name == name))
        if company is None:
            company = Company(name=name, ats_type="workday")
            session.add(company)
            await session.flush()
        await _store(session, company, list(listings))
        await session.commit()
        return company.id


async def _postings(maker) -> dict[str | None, Posting]:
    async with maker() as session:
        return {row.external_id: row for row in await session.scalars(select(Posting))}


@pytest.mark.parametrize("pasted", [BOARD_LINK, f"{BOARD_LINK}/?utm_source=mail&gh_src=x"])
async def test_the_crawler_takes_over_a_hand_added_job_with_the_same_link(
    client, committing_sessionmaker, pasted
):
    added = await _add(client, url=pasted)

    listings = [_listed("R701", BOARD_LINK), _listed("R702", f"{BOARD_LINK}2")]
    company_id = await _crawl(committing_sessionmaker, "Example", *listings)
    await _crawl(committing_sessionmaker, "Example", *listings)

    rows = await _postings(committing_sessionmaker)
    assert set(rows) == {"R701", "R702"}
    assert str(rows["R701"].id) == added["posting_id"]
    assert (rows["R701"].company_id, rows["R701"].url) == (company_id, BOARD_LINK)
    assert rows["R701"].description_raw == "The employer's text for R701."


async def test_a_hand_added_job_that_has_a_company_is_not_taken_over(
    client, committing_sessionmaker
):
    added = await _add(client, url=BOARD_LINK)
    first = await _crawl(committing_sessionmaker, "Example", _listed("R701", BOARD_LINK))

    second = await _crawl(committing_sessionmaker, "Globex", _listed("G1", BOARD_LINK))

    rows = await _postings(committing_sessionmaker)
    assert (str(rows["R701"].id), rows["R701"].company_id) == (added["posting_id"], first)
    assert rows["G1"].company_id == second


@pytest.mark.parametrize(
    "listings",
    [
        pytest.param([("1", f"{BOARD_LINK}?job=2")], id="another query"),
        pytest.param([("1", f"{BOARD_LINK}#/job/2")], id="another route after the hash"),
        pytest.param([("1", BOARD_LINK), ("2", BOARD_LINK)], id="one link for two jobs"),
    ],
)
async def test_a_link_that_does_not_name_this_job_takes_nothing_over(
    client, committing_sessionmaker, listings
):
    added = await _add(client, url=BOARD_LINK)

    await _crawl(committing_sessionmaker, "Example", *(_listed(*item) for item in listings))

    rows = await _postings(committing_sessionmaker)
    assert len(rows) == len(listings) + 1
    assert str(rows[None].id) == added["posting_id"]


async def test_two_routes_after_the_hash_are_two_jobs(client, committing_sessionmaker):
    page = "https://careers.example.com/"
    first = await _add(client, url=f"{page}#/job/1", description="One.")

    second = await _add(client, url=f"{page}#/job/2", description="Two.")

    assert second["disposition"] == "created"
    assert second["posting_id"] != first["posting_id"]


async def test_the_batch_is_looked_up_in_one_query(client, committing_sessionmaker, engine):
    await _add(client, url=BOARD_LINK)
    lookups: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        if "posting_source_refs" in statement:
            lookups.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        await _crawl(
            committing_sessionmaker,
            "Example",
            *(_listed(f"N{n}", f"https://example.com/jobs/{n}") for n in range(50)),
        )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert len(lookups) == 1


# -- a stored job with no description ------------------------------------------


async def _store_bare(maker, **values) -> uuid.UUID:
    async with maker() as session:
        posting = Posting(**({"url": LINK, "title": "Stored title"} | values))
        session.add(posting)
        await session.commit()
        return posting.id


@pytest.mark.parametrize("external_id", ["career-ops-map:a", "42", None])
@pytest.mark.parametrize("text", [None, " \n"])
async def test_a_pasted_description_fills_in_a_stored_job_without_one(
    client, bare_candidate, committing_sessionmaker, external_id, text
):
    posting_id = await _store_bare(
        committing_sessionmaker, external_id=external_id, description_raw=text
    )

    body = await _add(client)

    assert (body["disposition"], body["posting_id"]) == ("filled", str(posting_id))
    assert "description was added" in body["message"]
    assert body["in_search_area"] is True
    await _score(committing_sessionmaker)
    row = (await _postings(committing_sessionmaker))[external_id]
    assert (row.id, row.description_raw) == (posting_id, JOB["description"])
    assert (row.title, row.location) == ("Stored title", JOB["location"])
    card = (await client.get("/matches")).json()[0]
    assert (card["posting_id"], card["is_lead"]) == (str(posting_id), False)
    assert card["company"] == JOB["company"]

    again = await _add(client, description="Different text.")

    assert again["disposition"] == "same_link"
    rows = await _postings(committing_sessionmaker)
    assert rows[external_id].description_raw == JOB["description"]


async def test_a_filled_in_lead_can_be_applied_to(
    client, complete_candidate, committing_sessionmaker
):
    await _store_bare(committing_sessionmaker, external_id="career-ops-map:a")
    application = {**complete_candidate, "url": LINK}
    assert (await client.post("/applications", json=application)).status_code == 409

    await _add(client)

    assert (await client.post("/applications", json=application)).status_code == 201


async def test_filling_in_keeps_the_place_the_board_gave(client, committing_sessionmaker):
    offices = [{"raw": "Austin", "country_code": "US", "state_code": "TX", "source_remote": False}]
    await _store_bare(
        committing_sessionmaker, external_id="42", location="Austin", locations_json=offices
    )

    body = await _add(client, description="This role is fully remote.")

    row = (await _postings(committing_sessionmaker))["42"]
    assert (row.location, row.country_code, row.is_remote) == ("Austin", "US", False)
    assert body["in_search_area"] is False


async def test_filling_in_a_closed_job_leaves_it_closed(client, committing_sessionmaker):
    await _store_bare(committing_sessionmaker, closed_at=func.now())

    body = await _add(client)

    assert (body["disposition"], body["closed"]) == ("filled", True)
    assert "marked closed" in body["message"]


# -- which stored job a pasted one is ------------------------------------------


async def test_the_same_text_from_another_employer_is_another_job(client, committing_sessionmaker):
    first = await _add(client)
    other = await _add(client, url="https://jobs.example.org/9", company="Globex")
    again = await _add(client, url="https://jobs.example.org/10", company=" EXAMPLE ")

    assert (other["disposition"], again["disposition"]) == ("created", "same_text")
    assert again["posting_id"] == first["posting_id"] != other["posting_id"]
    history = (await client.get(f"/postings/{first['posting_id']}/history")).json()
    assert history["company"].strip().lower() == "example"


async def test_the_pasted_text_stays_in_the_history_when_the_crawler_takes_over(
    client, committing_sessionmaker
):
    pasted = "Python is required. Salary: $100,000 - $120,000 per year."
    added = await _add(client, url=BOARD_LINK, description=pasted)

    listing = _listed("R701", BOARD_LINK, title="Senior Data Engineer")
    for _ in range(2):  # a repeat crawl adds no version
        await _crawl(committing_sessionmaker, "Example", listing)

    async with committing_sessionmaker() as session:
        posting = (await session.scalars(select(Posting))).one()
        assert (posting.title, posting.description_raw) == (listing.title, listing.description_raw)
        assert PASTED_TEXT_KEY not in posting.requirements_json
        old, new = await history(session, uuid.UUID(added["posting_id"]))
    assert (old.version, old.title) == (1, JOB["title"])
    assert old.requirements_json[PASTED_TEXT_KEY] == pasted
    assert (new.version, new.title) == (2, listing.title)
    assert PASTED_TEXT_KEY not in new.requirements_json
    page = (await client.get(f"/postings/{added['posting_id']}/history")).json()
    assert "100,000" in page["versions"][0]["pay"]


async def _store_board(maker, company: dict, *urls: str) -> list[uuid.UUID]:
    async with maker() as session:
        board = Company(name="Example", ats_type="workday", **company)
        session.add(board)
        await session.flush()
        rows = [
            Posting(company_id=board.id, external_id=str(n), url=url, description_raw="Board text.")
            for n, url in enumerate(urls)
        ]
        session.add_all(rows)
        await session.commit()
        return [row.id for row in rows]


@pytest.mark.parametrize(
    "company",
    [
        pytest.param({"careers_url": "https://careers.example.com/all"}, id="careers page"),
        pytest.param({"domain": "example.com"}, id="company site"),
    ],
)
async def test_a_crawled_job_is_found_by_its_link_with_other_tracking_tags(
    client, committing_sessionmaker, company
):
    page = "https://careers.example.com/jobs/7"
    stored, _ = await _store_board(
        committing_sessionmaker, company, f"{page}?utm_source=board", f"{page}1?utm_source=board"
    )

    again = await _add(client, url=f"{page}?gh_src=mail", description="Edited text.")
    other = await _add(client, url=f"{page}2?gh_src=mail", description="Edited text.")

    assert (again["disposition"], again["posting_id"]) == ("same_link", str(stored))
    assert other["disposition"] == "created"


async def test_the_host_lookup_does_not_read_the_whole_postings_table(
    committing_sessionmaker,
):
    async with committing_sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO companies (id, name, careers_url)"
                " SELECT gen_random_uuid(), 'c' || n, 'https://c' || n || '.example.com/jobs'"
                " FROM generate_series(1, 500) n"
            )
        )
        await session.execute(
            text(
                "INSERT INTO postings (id, company_id, external_id, url)"
                " SELECT gen_random_uuid(), id, n::text, careers_url || '/' || n"
                " FROM companies, generate_series(1, 40) n"
            )
        )
        for table in ("companies", "postings", "posting_copies"):
            await session.execute(text(f"ANALYZE {table}"))
        statement = same_host_links("https://c7.example.com/jobs/3?utm_source=mail")
        found = (await session.execute(statement)).all()
        sql = statement.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
        plan = "\n".join(
            await session.scalars(text("EXPLAIN ANALYZE " + str(sql).replace(":", "\\:")))
        )

    assert len(found) == 40
    assert "ix_postings_company_id" in plan, plan
    assert "Seq Scan on postings" not in plan, plan


async def test_two_fragments_with_a_number_are_two_jobs(client, committing_sessionmaker):
    page = "https://careers.example.com/open"
    first = await _add(client, url=f"{page}#job-123", description="One.")
    second = await _add(client, url=f"{page}#job-456", description="Two.")
    again = await _add(client, url=f"{page}?utm_source=mail#job-123", description="Three.")

    assert second["disposition"] == "created"
    assert (again["disposition"], again["posting_id"]) == ("same_link", first["posting_id"])
    assert link_key(f"{page}#apply") == link_key(page)


@pytest.mark.parametrize("location", [JOB["location"], "London, UK"])
async def test_the_message_says_it_reads_the_saved_settings(client, location):
    body = await _add(client, location=location)

    assert "your saved search settings" in body["message"].lower()
