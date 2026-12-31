"""The match feed — §9 Phase 5's read side."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Match, Posting


@pytest.fixture
async def scored(client: AsyncClient, worker_session: AsyncSession, complete_candidate) -> dict:
    profile_id = uuid.UUID(complete_candidate["profile_id"])

    strong = Posting(url="https://boards.greenhouse.io/acme/jobs/1", title="Staff Backend Engineer")
    weak = Posting(url="https://boards.greenhouse.io/acme/jobs/2", title="Sales Development Rep")
    worker_session.add_all([strong, weak])
    await worker_session.flush()

    worker_session.add_all(
        [
            Match(
                profile_id=profile_id,
                posting_id=strong.id,
                score=0.88,
                reasons_json={"title_similarity": 0.91, "body_similarity": 0.85, "excluded_by": []},
            ),
            Match(
                profile_id=profile_id,
                posting_id=weak.id,
                score=0.21,
                reasons_json={
                    "title_similarity": 0.2,
                    "body_similarity": 0.22,
                    "excluded_by": ["seniority"],
                },
            ),
        ]
    )
    await worker_session.commit()
    return {"profile_id": str(profile_id), "strong": strong.url, "weak": weak.url}


async def test_best_first(client: AsyncClient, scored) -> None:
    feed = await client.get("/matches", params={"profile_id": scored["profile_id"]})
    assert feed.status_code == 200, feed.text

    rows = feed.json()
    assert [r["url"] for r in rows] == [scored["strong"], scored["weak"]]


async def test_the_reasoning_travels_with_the_score(client: AsyncClient, scored) -> None:
    """A ranking without its reasoning is one the owner has to take on trust."""
    rows = (await client.get("/matches", params={"profile_id": scored["profile_id"]})).json()

    top = rows[0]
    assert top["title_similarity"] == pytest.approx(0.91)
    assert top["body_similarity"] == pytest.approx(0.85)
    # And the hard filter that ruled the weak one out is named, not hidden.
    assert rows[1]["excluded_by"] == ["seniority"]


async def test_min_score_filters(client: AsyncClient, scored) -> None:
    rows = (
        await client.get("/matches", params={"profile_id": scored["profile_id"], "min_score": 0.5})
    ).json()
    assert [r["url"] for r in rows] == [scored["strong"]]


async def test_applied_postings_can_be_hidden(
    client: AsyncClient, scored, complete_candidate
) -> None:
    """Once a search is under way the question is what is left, not what is done."""
    created = await client.post(
        "/applications", json={**complete_candidate, "url": scored["strong"]}
    )
    assert created.status_code == 201, created.text

    rows = (
        await client.get(
            "/matches",
            params={"profile_id": scored["profile_id"], "include_applied": "false"},
        )
    ).json()
    assert [r["url"] for r in rows] == [scored["weak"]]


async def test_unknown_profile_is_404(client: AsyncClient) -> None:
    missing = await client.get(
        "/matches", params={"profile_id": "00000000-0000-0000-0000-000000000000"}
    )
    assert missing.status_code == 404


# --------------------------------------------------------------------------
# Search filters — the owner's input, not a reading of their profile
# --------------------------------------------------------------------------


@pytest.fixture
async def varied(client: AsyncClient, worker_session: AsyncSession, complete_candidate) -> str:
    """Postings that differ on every axis a filter can cut."""
    profile_id = uuid.UUID(complete_candidate["profile_id"])

    rows = [
        ("Senior Backend Engineer", "Remote — US", "Python and PostgreSQL.", 0.9),
        ("Junior Backend Engineer", "Austin, TX", "Python, on-site role.", 0.8),
        ("Principal Data Engineer", "Remote — EU", "Spark and Kubernetes.", 0.7),
    ]
    for index, (title, location, body, score) in enumerate(rows):
        posting = Posting(
            url=f"https://boards.greenhouse.io/acme/jobs/{index}",
            title=title,
            location=location,
            description_raw=body,
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(profile_id=profile_id, posting_id=posting.id, score=score, reasons_json={})
        )
    await worker_session.commit()
    return str(profile_id)


async def _titles(client: AsyncClient, profile_id: str, **params) -> list[str]:
    # `us_only` is on by standing preference (Settings.search_us_only), and the
    # `varied` fixture carries a "Remote — EU" row on purpose so the remote and
    # seniority axes have something to cut. These tests are about those axes,
    # so they opt out; the US filter has its own tests below.
    params.setdefault("us_only", "false")
    response = await client.get("/matches", params={"profile_id": profile_id, **params})
    assert response.status_code == 200, response.text
    return [row["title"] for row in response.json()]


async def test_remote_filter(client: AsyncClient, varied) -> None:
    assert await _titles(client, varied, remote="true") == [
        "Senior Backend Engineer",
        "Principal Data Engineer",
    ]
    assert await _titles(client, varied, remote="false") == ["Junior Backend Engineer"]


async def test_seniority_range(client: AsyncClient, varied) -> None:
    assert await _titles(client, varied, min_seniority="senior") == [
        "Senior Backend Engineer",
        "Principal Data Engineer",
    ]
    assert await _titles(client, varied, max_seniority="junior") == ["Junior Backend Engineer"]


async def test_keywords_and_location(client: AsyncClient, varied) -> None:
    assert await _titles(client, varied, keywords="kubernetes") == ["Principal Data Engineer"]
    assert await _titles(client, varied, locations="Austin") == ["Junior Backend Engineer"]


async def test_each_card_says_where_its_keywords_matched(client: AsyncClient, varied) -> None:
    """The words either side of a hit travel with the card, one per keyword."""
    response = await client.get(
        "/matches",
        params={"profile_id": varied, "us_only": "false", "keywords": "spark, data engineer"},
    )

    assert response.status_code == 200, response.text
    [card] = response.json()
    assert card["keyword_hits"] == [
        {
            "keyword": "spark",
            "field": "description",
            "before": "",
            "match": "Spark",
            "after": "and Kubernetes.",
        },
        {
            "keyword": "data engineer",
            "field": "title",
            "before": "Principal",
            "match": "Data Engineer",
            "after": "",
        },
    ]


async def test_a_search_without_keywords_sends_no_hits(client: AsyncClient, varied) -> None:
    rows = (await client.get("/matches", params={"profile_id": varied, "us_only": "false"})).json()

    assert rows and all(row["keyword_hits"] == [] for row in rows)


async def test_filters_combine(client: AsyncClient, varied) -> None:
    assert await _titles(client, varied, remote="true", keywords="python") == [
        "Senior Backend Engineer"
    ]


async def test_an_unknown_seniority_is_rejected_not_ignored(client: AsyncClient, varied) -> None:
    """Silently ignoring it would return everything and look like a match."""
    response = await client.get(
        "/matches", params={"profile_id": varied, "min_seniority": "wizard"}
    )
    assert response.status_code == 400
    assert "wizard" in response.json()["error"]["message"]


async def test_the_limit_applies_after_filtering(client: AsyncClient, varied) -> None:
    """A narrow search should still fill a page, not return whatever survived
    an unfiltered slice."""
    titles = await _titles(client, varied, remote="true", limit=2)
    assert len(titles) == 2


async def test_the_summary_counts_rather_than_measuring_a_page(
    client: AsyncClient, complete_candidate: dict[str, str], worker_session
) -> None:
    """`GET /matches` is a page — it caps at 200 and defaults to 50.

    The dashboard read that page length as a total and reported "50 matches"
    against a database holding 1,853. A count has to come from a count, so
    this route exists and the feed route is not asked to be one.
    """
    import uuid as _uuid

    from packages.core.models import Match, Posting

    profile_id = _uuid.UUID(complete_candidate["profile_id"])
    for index in range(60):
        posting = Posting(url=f"https://example.com/summary/{index}", title=f"Role {index}")
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(
                profile_id=profile_id,
                posting_id=posting.id,
                score=0.5,
                decision="interested" if index < 3 else None,
            )
        )
    await worker_session.commit()

    body = (await client.get("/matches/summary")).json()

    assert body["total"] == 60
    assert body["interested"] == 3
    assert body["undecided"] == 57
    # The feed still returns a page, which is the distinction being drawn.
    assert len((await client.get("/matches?limit=50")).json()) == 50


async def test_a_decision_is_recorded_by_a_plain_post(
    client: AsyncClient, complete_candidate: dict[str, str], worker_session
) -> None:
    """The route the swipe deck reaches, via a Server Action.

    Calling it from the browser instead sent a CORS preflight the API answers
    with 405, so every swipe failed and the page reported the API unreachable.
    The API is deliberately loopback-only and unauthenticated — widening it to
    a browser origin would open exactly what that rule protects — so the
    request belongs on the Next server.
    """
    import uuid as _uuid

    from packages.core.models import Match, Posting

    posting = Posting(url="https://example.com/decide/1", title="Engineer")
    worker_session.add(posting)
    await worker_session.flush()
    match = Match(
        profile_id=_uuid.UUID(complete_candidate["profile_id"]),
        posting_id=posting.id,
        score=0.4,
    )
    worker_session.add(match)
    await worker_session.commit()

    response = await client.post(f"/matches/{match.id}/decision", json={"decision": "interested"})

    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "interested"
    assert (await client.get("/matches/summary")).json()["interested"] == 1


async def test_an_unknown_decision_is_refused(
    client: AsyncClient, complete_candidate: dict[str, str], worker_session
) -> None:
    import uuid as _uuid

    from packages.core.models import Match, Posting

    posting = Posting(url="https://example.com/decide/2", title="Engineer")
    worker_session.add(posting)
    await worker_session.flush()
    match = Match(
        profile_id=_uuid.UUID(complete_candidate["profile_id"]), posting_id=posting.id, score=0.4
    )
    worker_session.add(match)
    await worker_session.commit()

    response = await client.post(f"/matches/{match.id}/decision", json={"decision": "maybe"})

    assert response.status_code == 400
    assert "interested" in response.json()["error"]["message"]


# --------------------------------------------------------------------------
# United States only, California first
# --------------------------------------------------------------------------


@pytest.fixture
async def spread(client: AsyncClient, worker_session: AsyncSession, complete_candidate) -> str:
    """One posting per tier, scored so that score and locality disagree.

    The Texan role is the best match and the Bay Area one the worst, which is
    the only arrangement that can tell "California first" apart from "the
    ordering happened to already be right".

    The Texan role is *remote* because the search area only reaches on-site
    into California; on-site in Austin is filtered out before ranking, and
    this fixture is about the ordering rather than the cut.
    """
    profile_id = uuid.UUID(complete_candidate["profile_id"])

    rows = [
        ("Austin Engineer", "Remote - Austin, TX", 0.95),
        ("Bangalore Engineer", "Bengaluru, India", 0.93),
        ("LA Engineer", "Los Angeles, CA", 0.60),
        ("SF Engineer", "San Francisco, CA", 0.40),
    ]
    for index, (title, location, score) in enumerate(rows):
        posting = Posting(
            url=f"https://boards.greenhouse.io/spread/jobs/{index}",
            title=title,
            location=location,
            description_raw="Python.",
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(profile_id=profile_id, posting_id=posting.id, score=score, reasons_json={})
        )
    await worker_session.commit()
    return str(profile_id)


async def _feed(client: AsyncClient, profile_id: str, **params) -> list[str]:
    response = await client.get("/matches", params={"profile_id": profile_id, **params})
    assert response.status_code == 200, response.text
    return [row["title"] for row in response.json()]


async def test_the_feed_is_united_states_only_without_being_asked(
    client: AsyncClient, spread
) -> None:
    """§1: the owner's standing filter, applied without retyping it each time."""
    assert "Bangalore Engineer" not in await _feed(client, spread)


async def test_california_outranks_a_better_scoring_posting_elsewhere(
    client: AsyncClient, spread
) -> None:
    """The Texan role scores highest and still sorts below both Californian ones."""
    assert await _feed(client, spread) == [
        "SF Engineer",
        "LA Engineer",
        "Austin Engineer",
    ]


async def test_score_still_orders_within_a_tier(client: AsyncClient, spread) -> None:
    """Locality tiers the feed; it does not replace the score inside a tier."""
    feed = await _feed(client, spread)
    assert feed.index("SF Engineer") < feed.index("LA Engineer")


async def test_the_ordering_happens_before_the_limit(client: AsyncClient, spread) -> None:
    """The regression this rewrite exists to avoid.

    Rows arrive score-ordered, so truncating while iterating would take the
    top `limit` by score and only then sort those — the Bay Area posting,
    worst-scoring of the four, would never survive a limit of one.
    """
    assert await _feed(client, spread, limit=1) == ["SF Engineer"]


async def test_the_filter_can_be_turned_off_for_one_call(client: AsyncClient, spread) -> None:
    assert "Bangalore Engineer" in await _feed(client, spread, us_only="false")


# --------------------------------------------------------------------------
# On-site is California only
# --------------------------------------------------------------------------


@pytest.fixture
async def onsite(client: AsyncClient, worker_session: AsyncSession, complete_candidate) -> str:
    """Two on-site roles and one remote, all domestic."""
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    rows = [
        ("SF Desk", "San Francisco, CA", 0.50),
        ("Chicago Desk", "Chicago, IL", 0.95),
        ("Anywhere US", "Remote - US", 0.60),
    ]
    for index, (title, location, score) in enumerate(rows):
        posting = Posting(
            url=f"https://boards.greenhouse.io/onsite/jobs/{index}",
            title=title,
            location=location,
            description_raw="Python.",
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(profile_id=profile_id, posting_id=posting.id, score=score, reasons_json={})
        )
    await worker_session.commit()
    return str(profile_id)


async def test_an_onsite_role_outside_california_is_dropped(client: AsyncClient, onsite) -> None:
    """A job in another state is a move, not a commute — and the Chicago role
    is the best-scoring of the three, so nothing but the area rule drops it."""
    feed = await _feed(client, onsite)
    assert "Chicago Desk" not in feed
    assert feed == ["SF Desk", "Anywhere US"]


async def test_the_onsite_rule_can_be_turned_off_for_one_call(client: AsyncClient, onsite) -> None:
    """What someone willing to relocate would ask for."""
    assert "Chicago Desk" in await _feed(client, onsite, remote_outside_california="false")


async def test_a_posting_with_no_location_is_kept_but_ranks_last(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate
) -> None:
    """Silence is not evidence of a foreign office."""
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    rows = [("Placed", "Remote - Austin, TX"), ("Unsaid", None)]
    for index, (title, location) in enumerate(rows):
        posting = Posting(
            url=f"https://boards.greenhouse.io/blank/jobs/{index}", title=title, location=location
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(profile_id=profile_id, posting_id=posting.id, score=0.9, reasons_json={})
        )
    await worker_session.commit()

    assert await _feed(client, str(profile_id)) == ["Placed", "Unsaid"]
    assert await _feed(client, str(profile_id), allow_unknown_location="false") == ["Placed"]


def test_an_absent_rubric_is_null_not_an_empty_dict() -> None:
    """`{}` is truthy in JavaScript, and the dashboard reaches *into* these.

    Found by loading `/matches` in a real browser: it answered **500** for the
    whole route. `match.rubric && match.rubric.dimensions.length` passed the
    guard on `{}` and then read `.length` off `undefined`, and because the page
    is a server component one bad card takes the route with it, not one card.
    `match.legitimacy && match.legitimacy.tier !== ...` is the same shape 26
    lines further down and would have crashed next.

    The frontend type already said `Rubric | null`. Nothing was wrong with the
    guards; the wire format disagreed with the type they were written against.
    """
    from packages.core.schemas import MatchOut

    fields = MatchOut.model_fields
    for name in ("rubric", "legitimacy"):
        assert fields[name].default is None, f"{name} must default to None, not {{}}"
        assert type(None) in getattr(fields[name].annotation, "__args__", ()), (
            f"{name} must be nullable on the wire"
        )


@pytest.fixture
async def authorization_feed(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate
) -> str:
    """Three postings: one that refuses to sponsor, one restricted, one silent."""
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    postings = [
        Posting(
            url="https://boards.greenhouse.io/acme/jobs/10",
            title="Backend Engineer",
            description_raw="Build services in Python. We do not offer visa sponsorship.",
        ),
        Posting(
            url="https://boards.greenhouse.io/acme/jobs/11",
            title="Platform Engineer",
            description_raw="Support classified workloads. US citizens only.",
        ),
        Posting(
            url="https://boards.greenhouse.io/acme/jobs/12",
            title="Data Engineer",
            description_raw="Own the warehouse. Great team, competitive salary.",
        ),
    ]
    worker_session.add_all(postings)
    await worker_session.flush()
    worker_session.add_all(
        [
            Match(profile_id=profile_id, posting_id=p.id, score=score, reasons_json={})
            for p, score in zip(postings, (0.9, 0.8, 0.7), strict=True)
        ]
    )
    await worker_session.commit()
    return str(profile_id)


async def test_every_match_carries_what_the_posting_said_about_authorization(
    client: AsyncClient, authorization_feed: str
) -> None:
    """Including — especially — the ones where it said nothing.

    A field present only on restricted postings teaches the reader that its
    absence means "fine", so a posting nobody has checked would look identical
    to one that explicitly sponsors.
    """
    rows = (await client.get("/matches", params={"profile_id": authorization_feed})).json()
    assert len(rows) == 3
    assert all("eligibility" in row for row in rows)

    refuses, restricted, silent = rows
    assert refuses["eligibility"]["sponsorship"] == "unavailable"
    assert restricted["eligibility"]["citizenship"] == "citizens_only"
    assert silent["eligibility"] == {
        "sponsorship": "unstated",
        "citizenship": "unstated",
        "certain": False,
        "summary": "Unknown — verify with employer",
        "evidence": [],
    }


async def test_an_explicit_restriction_arrives_with_the_posting_s_own_words(
    client: AsyncClient, authorization_feed: str
) -> None:
    """A restriction asserted without its wording is unauditable, and this one
    decides whether the owner spends an hour on an application they cannot
    accept."""
    rows = (await client.get("/matches", params={"profile_id": authorization_feed})).json()

    evidence = rows[0]["eligibility"]["evidence"]
    assert evidence == [
        {"claim": "sponsorship_unavailable", "quote": "We do not offer visa sponsorship."}
    ]
    assert rows[1]["eligibility"]["evidence"] == [
        {"claim": "citizens_only", "quote": "US citizens only."}
    ]


async def test_the_feed_claims_nothing_about_opt_or_e_verify(
    client: AsyncClient, authorization_feed: str
) -> None:
    """None of it follows from a posting not mentioning visas."""
    body = (await client.get("/matches", params={"profile_id": authorization_feed})).text.lower()
    for claim in ("opt-friendly", "stem-opt", "e-verify", "h-1b sponsor"):
        assert claim not in body


@pytest.fixture
async def experience_feed(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate
) -> str:
    """Three postings: one that requires years, one that prefers them, one silent."""
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    postings = [
        Posting(
            url="https://boards.greenhouse.io/acme/jobs/20",
            title="Staff Backend Engineer",
            description_raw="Requirements\n10+ years of software engineering experience",
        ),
        Posting(
            url="https://boards.greenhouse.io/acme/jobs/21",
            title="Backend Engineer",
            description_raw="Nice to have\n8+ years of experience with Kubernetes",
        ),
        Posting(
            url="https://boards.greenhouse.io/acme/jobs/22",
            title="Data Engineer",
            description_raw="Own the warehouse. We will teach you the rest.",
        ),
    ]
    worker_session.add_all(postings)
    await worker_session.flush()
    worker_session.add_all(
        [
            Match(profile_id=profile_id, posting_id=p.id, score=score, reasons_json={})
            for p, score in zip(postings, (0.9, 0.8, 0.7), strict=True)
        ]
    )
    await worker_session.commit()
    return str(profile_id)


async def test_a_posting_that_demands_years_says_so_with_its_own_line(
    client: AsyncClient, experience_feed: str
) -> None:
    """Read live, like the authorization line, and for the same two reasons.

    A posting scored before this reading existed has nothing in its stored
    `reasons_json`, and the filter and the card must not be able to disagree —
    both call `filters.experience_of`.
    """
    rows = (await client.get("/matches", params={"profile_id": experience_feed})).json()

    required = rows[0]["experience"]
    assert required["mandatory_minimum"] == 10
    assert required["summary"] == "requires 10+ years"
    assert required["demands"][0]["quote"] == "10+ years of software engineering experience"


async def test_a_preferred_demand_is_carried_as_preferred(
    client: AsyncClient, experience_feed: str
) -> None:
    """The card renders the difference, because the filter acts on only one of them."""
    rows = (await client.get("/matches", params={"profile_id": experience_feed})).json()

    preferred = rows[1]["experience"]
    assert preferred["mandatory_minimum"] is None
    assert preferred["preferred_minimum"] == 8
    assert [d["demand"] for d in preferred["demands"]] == ["preferred"]


async def test_a_posting_with_no_years_requirement_carries_null(
    client: AsyncClient, experience_feed: str
) -> None:
    """Null, not an "unknown" — and this is the one place it differs from authorization.

    A posting that does not mention visas has left a question open, so that line
    is rendered every time and says "Unknown — verify with employer". A posting
    that does not mention years has no requirement, and inventing an unknown
    there would put a worry on every card in the feed.
    """
    rows = (await client.get("/matches", params={"profile_id": experience_feed})).json()
    assert rows[2]["experience"] is None


async def test_posting_evidence_filters(client, worker_session, complete_candidate):
    from packages.core.models import Company

    profile_id = uuid.UUID(complete_candidate["profile_id"])

    company = Company(name="Acme", ats_type="greenhouse")
    worker_session.add(company)
    await worker_session.flush()
    rows = [
        ("unknown", None, None, False),
        ("greenhouse", "unmapped", "unmapped", None),
        ("lever", "hybrid", "part_time", False),
        ("ashby", "onsite", "internship", False),
        ("ashby", "remote", "contract", True),
        ("ashby", None, "full_time", True),
        (None, None, None, None),
    ]
    for index, (source, arrangement, employment, remote) in enumerate(rows):
        posting = Posting(
            title=f"Posting {index}",
            url=f"https://example.com/{index}",
            company_id=company.id,
            ats_type=source,
            work_arrangement=arrangement,
            employment_type=employment,
            is_remote=remote,
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(
                profile_id=profile_id,
                posting_id=posting.id,
                score=0.9 - index / 10,
                reasons_json={},
            )
        )
    await worker_session.commit()

    for filters, expected in [
        ({}, list(range(len(rows)))),
        ({"work_arrangement": "remote"}, [4, 5]),
        ({"work_arrangement": "hybrid"}, [2]),
        ({"work_arrangement": "onsite"}, [3]),
        ({"employment_type": "part_time"}, [2]),
        ({"employment_type": "internship"}, [3]),
        ({"employment_type": "contract"}, [4]),
        ({"employment_type": "full_time"}, [5]),
        ({"source": "ashby"}, [3, 4, 5]),
        ({"source": "greenhouse"}, [1]),
        (
            {
                "source": "ashby",
                "work_arrangement": "remote",
                "employment_type": "full_time",
                "remote": "true",
                "limit": 1,
            },
            [5],
        ),
        ({"source": "ashby", "work_arrangement": "remote", "remote": "false"}, []),
    ]:
        assert await _titles(client, str(profile_id), **filters) == [
            f"Posting {index}" for index in expected
        ]


async def test_rippling_conflict_survives_feed_refresh(client, worker_session, complete_candidate):
    import json

    from sqlalchemy import select

    from packages.core.models import Company
    from packages.crawler import rippling
    from packages.crawler.crawl import _store

    title = "Software Engineer (Remote)"
    place = {"name": "San Francisco, CA"}
    bare = {"id": "1", "name": title, "locations": [place]}
    boolean_only = {"id": "2", "name": "Backend Engineer (Remote)", "locations": [place]}

    def listings(*items):
        query = {"queryKey": ["board", "acme", "job-posts"], "state": {"data": {"items": items}}}
        data = {"props": {"pageProps": {"dehydratedState": {"queries": [query]}}}}
        rows, _, _, _ = rippling.parse_page(
            f'<script id="__NEXT_DATA__">{json.dumps(data)}</script>', "acme"
        )
        return rippling.merge_rows(rows)

    company = Company(name="Acme", ats_type="rippling")
    worker_session.add(company)
    await worker_session.flush()
    await _store(worker_session, company, listings(bare, boolean_only), us_only=False)
    postings = (
        await worker_session.execute(
            select(Posting.id, Posting.is_remote, Posting.work_arrangement)
            .where(Posting.company_id == company.id)
            .order_by(Posting.external_id)
        )
    ).all()
    assert [(row.is_remote, row.work_arrangement) for row in postings] == [(True, None)] * 2
    profile_id = complete_candidate["profile_id"]
    worker_session.add_all(
        Match(profile_id=uuid.UUID(profile_id), posting_id=row.id, score=score, reasons_json={})
        for row, score in zip(postings, (0.9, 0.8), strict=True)
    )
    await worker_session.commit()

    both = [title, boolean_only["name"]]
    assert await _titles(client, profile_id, work_arrangement="remote") == both
    conflict = listings(
        {**bare, "locations": [{**place, "workplaceType": "ON_SITE"}]},
        {**bare, "locations": [{**place, "workplaceType": "Remote"}]},
    )
    change = await _store(worker_session, company, conflict, us_only=False, partial=True)
    await worker_session.commit()

    assert await _titles(client, profile_id, work_arrangement="remote") == [boolean_only["name"]]
    assert change.updated == [postings[0].id]
    assert (
        await worker_session.execute(
            select(Posting.is_remote, Posting.work_arrangement).where(Posting.id == postings[0].id)
        )
    ).one() == (True, None)
    assert await _titles(client, profile_id, work_arrangement="onsite") == []
    assert await _titles(client, profile_id, work_arrangement="hybrid") == []
    assert await _titles(client, profile_id, remote="true") == both
    assert await _titles(client, profile_id) == both

    await _store(worker_session, company, listings(bare), us_only=False, partial=True)
    await worker_session.commit()
    assert await _titles(client, profile_id, work_arrangement="remote") == [boolean_only["name"]]

    change = await _store(worker_session, company, listings(bare, boolean_only), us_only=False)
    await worker_session.commit()
    assert change.updated == [postings[0].id]
    assert await _titles(client, profile_id, work_arrangement="remote") == both


async def test_my_matches_ids_agree_with_api(
    client, worker_session, complete_candidate, monkeypatch
):
    from httpx import ASGITransport

    from apps.api.main import app
    from apps.mcp import server as mcp_server
    from apps.mcp.client import JobrunnerClient
    from tests.test_mcp import call

    profile_id = complete_candidate["profile_id"]
    for index, source in enumerate(["lever", "ashby"]):
        posting = Posting(
            title=f"Remote Engineer {index}",
            url=f"https://example.com/{index}",
            ats_type=source,
            work_arrangement="remote",
            employment_type="contract",
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(
                profile_id=uuid.UUID(profile_id),
                posting_id=posting.id,
                score=0.9,
                reasons_json={},
            )
        )
    await worker_session.commit()
    bound = JobrunnerClient(
        base_url="http://localhost", transport=ASGITransport(app=app, client=("127.0.0.1", 1))
    )
    monkeypatch.setattr(mcp_server, "_client", bound)
    options = {
        "profile_id": profile_id,
        "work_arrangement": "remote",
        "employment_type": "contract",
        "source": "ashby",
        "limit": 5,
    }
    response = await client.get("/matches", params=options)
    assert response.status_code == 200
    payload = await call("my_matches", **options)
    whole = await call("my_matches", **options, detail="full")
    [api_row] = response.json()
    assert [entry["posting_id"] for entry in payload["matches"]] == [api_row["posting_id"]]
    assert [entry["id"] for entry in whole["matches"]] == [api_row["id"]]


@pytest.mark.parametrize("key", ["work_arrangement", "employment_type", "source"])
@pytest.mark.parametrize("value", ["", "unknown"])
async def test_invalid_posting_evidence_filter(client, key, value):
    response = await client.get("/matches", params={key: value})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
