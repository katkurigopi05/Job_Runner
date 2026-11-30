"""A refused posting is remembered, so the matching pass can reach past it.

`postings_needing_scoring` takes the newest open postings a profile has no `Match`
row for, 2,000 a pass, and a posting a hard filter refuses gets no row. So every
pass took the same refused postings again. On the owner's database on 2026-11-28
the newest 2,000 unmatched postings were all refused, and 11,631 postings that
would qualify sat behind them, never scored.

A refusal is now recorded as a `MatchCheck`, never as a zero-score `Match` row,
which would empty the labelling stream that is defined as "no Match row". The record
holds only while what decided it holds: the profile fields and setting the filters
read, the filters' own code, and the posting's content and location columns.
"""

from __future__ import annotations

import ast
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from packages.core.config import get_settings
from packages.core.models import Candidate, Match, MatchCheck, Posting, Profile, Project, User
from packages.matching import match_checks, score
from packages.matching.active import Stream, next_batch
from packages.matching.embed import LexicalEmbedder
from packages.matching.incremental import postings_needing_scoring
from packages.matching.match_checks import FILTER_INPUTS, FILTER_MODULES, filters_digest
from packages.matching.score import score_and_store

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)
ABROAD = "Berlin, Germany"
IN_AREA = "San Francisco, CA"
MATCHING = Path(__file__).parents[1] / "packages" / "matching"


async def _profile(db_session) -> Profile:
    user = User(email="owner@example.com")
    db_session.add(user)
    await db_session.flush()
    candidate = Candidate(
        user_id=user.id, name="Owner", email="owner@example.com", email_mode="self"
    )
    db_session.add(candidate)
    await db_session.flush()
    # A domestic location, or `location_matches` gives no opinion at all.
    profile = Profile(candidate_id=candidate.id, label="primary", location="San Francisco, CA, USA")
    db_session.add(profile)
    db_session.add(
        Project(
            candidate_id=candidate.id,
            source="github",
            external_id="primary-1",
            name="telemetry-pipeline",
            full_name="owner/telemetry-pipeline",
            url="https://github.com/owner/telemetry-pipeline",
            description="python django postgres service",
            language="Python",
            topics_json=["python", "django"],
        )
    )
    await db_session.flush()
    return profile


async def _posting(
    db_session, n: int, *, location: str, hours_old: int, content_hash: str | None = "hash"
) -> Posting:
    posting = Posting(
        url=f"https://example.com/jobs/{n}",
        external_id=f"job-{n}",
        title=f"Backend Engineer {n}",
        location=location,
        description_raw=f"python django postgres backend role number {n}",
        content_hash=None if content_hash is None else f"{content_hash}-{n}",
        first_seen_at=NOW - timedelta(hours=hours_old),
    )
    db_session.add(posting)
    await db_session.flush()
    return posting


async def _pass(db_session, profile: Profile, *, limit: int = 2, **kwargs: object) -> list[Posting]:
    batch = await postings_needing_scoring(db_session, profile, limit=limit, **kwargs)
    if batch:
        await score_and_store(db_session, profile, batch, embedder=LexicalEmbedder())
    return batch


def _ids(postings: list[Posting]) -> list[object]:
    return [p.id for p in postings]


async def _checks(db_session, profile: Profile) -> list[MatchCheck]:
    rows = await db_session.scalars(select(MatchCheck).where(MatchCheck.profile_id == profile.id))
    return list(rows.all())


# --------------------------------------------------------------------------
# The jam
# --------------------------------------------------------------------------


async def test_refused_postings_no_longer_fill_every_batch(db_session) -> None:
    profile = await _profile(db_session)
    refused = [await _posting(db_session, n, location=ABROAD, hours_old=n) for n in range(3)]
    qualifies = await _posting(db_session, 9, location=IN_AREA, hours_old=9)

    first = await _pass(db_session, profile)
    second = await _pass(db_session, profile)
    third = await _pass(db_session, profile)

    assert _ids(first) == _ids(refused[:2])
    assert _ids(second) == [refused[2].id, qualifies.id]
    assert third == []
    matched = await db_session.scalars(
        select(Match.posting_id).where(Match.profile_id == profile.id)
    )
    assert list(matched.all()) == [qualifies.id]


async def test_one_at_a_time_the_pass_still_reaches_the_oldest(db_session) -> None:
    profile = await _profile(db_session)
    for n in range(4):
        await _posting(db_session, n, location=ABROAD, hours_old=n)
    qualifies = await _posting(db_session, 9, location=IN_AREA, hours_old=9)

    seen = [await _pass(db_session, profile, limit=1) for _ in range(5)]

    assert seen[-1] == [qualifies]


async def test_a_refusal_is_recorded_with_what_decided_it(db_session) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    posting.country_code, posting.state_code, posting.is_remote = "DE", None, False
    # The summary columns agree with every office (`ck_postings_location_summary`).
    posting.locations_json = [{"raw": ABROAD, "country_code": "DE", "is_remote": False}]

    await _pass(db_session, profile)

    (check,) = await _checks(db_session, profile)
    assert check.posting_id == posting.id
    assert check.filters_digest == filters_digest(profile)
    assert check.content_hash == posting.content_hash
    assert (check.country_code, check.state_code, check.is_remote) == ("DE", None, False)
    assert check.locations_json == posting.locations_json
    assert any("outside the search area" in reason for reason in check.reasons_json)
    assert not await db_session.scalar(select(Match).where(Match.profile_id == profile.id))


# --------------------------------------------------------------------------
# A record holds only while what decided it holds
# --------------------------------------------------------------------------


async def test_editing_a_filter_input_rechecks(db_session) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    await _pass(db_session, profile)

    profile.target_seniority = "senior"
    await db_session.flush()

    assert _ids(await postings_needing_scoring(db_session, profile, limit=5)) == [posting.id]


async def test_flipping_the_remote_setting_rechecks(db_session, monkeypatch) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    settings = get_settings()
    await _pass(db_session, profile)

    monkeypatch.setattr(
        settings, "search_remote_outside_california", not settings.search_remote_outside_california
    )

    assert _ids(await postings_needing_scoring(db_session, profile, limit=5)) == [posting.id]


async def test_a_change_to_the_filters_code_rechecks(db_session, monkeypatch) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    await _pass(db_session, profile)

    monkeypatch.setattr(match_checks, "_SOURCE_DIGEST", "a-new-locality-vocabulary")

    assert _ids(await postings_needing_scoring(db_session, profile, limit=5)) == [posting.id]


async def test_a_changed_posting_is_rechecked(db_session) -> None:
    """A Workday description arriving later changes `content_hash`."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    await _pass(db_session, profile)

    posting.content_hash = "a-description-arrived"
    await db_session.flush()

    assert _ids(await postings_needing_scoring(db_session, profile, limit=5)) == [posting.id]


@pytest.mark.parametrize(
    "change",
    [
        {"country_code": "US"},
        # A state needs its country (`ck_postings_state_country`).
        {"country_code": "US", "state_code": "CA"},
        {"is_remote": True},
        {"locations_json": [{"raw": "Remote, US", "country_code": "US"}]},
    ],
    ids=["country_code", "state_code", "is_remote", "locations_json"],
)
async def test_a_changed_location_column_is_rechecked(db_session, change: dict) -> None:
    """The filters read these, and a backfill can change them without the content hash."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    await _pass(db_session, profile)

    for column, value in change.items():
        setattr(posting, column, value)
    await db_session.flush()

    assert _ids(await postings_needing_scoring(db_session, profile, limit=5)) == [posting.id]


async def test_a_changed_state_alone_is_rechecked(db_session) -> None:
    """On-site in New York is refused; a backfill that moves only its state must recheck it."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location="New York, NY", hours_old=1)
    posting.country_code, posting.state_code = "US", "NY"
    await db_session.flush()
    await _pass(db_session, profile)
    assert len(await _checks(db_session, profile)) == 1

    posting.state_code = "WA"
    await db_session.flush()

    assert _ids(await postings_needing_scoring(db_session, profile, limit=5)) == [posting.id]


async def test_a_posting_with_no_content_hash_is_not_recorded(db_session) -> None:
    """Nothing could say it changed, so it is checked every pass, as before."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1, content_hash=None)

    await _pass(db_session, profile)

    assert await _checks(db_session, profile) == []
    assert _ids(await postings_needing_scoring(db_session, profile, limit=5)) == [posting.id]


async def test_a_posting_that_comes_to_qualify_is_matched_and_its_record_cleared(
    db_session,
) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    await _pass(db_session, profile)
    assert len(await _checks(db_session, profile)) == 1

    # A profile located abroad gets no opinion from the area filter.
    profile.location = "Berlin, Germany"
    await db_session.flush()
    assert _ids(await _pass(db_session, profile)) == [posting.id]

    assert await _checks(db_session, profile) == []
    match = await db_session.scalar(select(Match).where(Match.profile_id == profile.id))
    assert match is not None and match.posting_id == posting.id


async def test_full_ignores_records_and_matches(db_session) -> None:
    profile = await _profile(db_session)
    refused = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    qualifies = await _posting(db_session, 2, location=IN_AREA, hours_old=2)
    await _pass(db_session, profile)

    everything = await postings_needing_scoring(db_session, profile, limit=5, full=True)

    assert _ids(everything) == [refused.id, qualifies.id]


async def test_a_rescore_of_the_whole_corpus_reads_its_records_in_chunks(
    db_session, monkeypatch
) -> None:
    """`make rescore` passes every open posting, and asyncpg takes 32,767 arguments.

    One `IN` list over 43,424 postings stopped the owner's first rescore after this
    table existed (2026-11-29). With chunks of two, five postings span three reads,
    and every record is still found, updated and never written twice.
    """
    monkeypatch.setattr(score, "_IN_CHUNK", 2)
    profile = await _profile(db_session)
    refused = [await _posting(db_session, n, location=ABROAD, hours_old=n) for n in range(5)]
    await score_and_store(db_session, profile, refused, embedder=LexicalEmbedder())

    for posting in refused:
        posting.content_hash = f"edited-{posting.external_id}"
    await db_session.flush()
    await score_and_store(db_session, profile, refused, embedder=LexicalEmbedder())

    checks = await _checks(db_session, profile)
    assert sorted(c.posting_id for c in checks) == sorted(p.id for p in refused)
    assert {c.content_hash for c in checks} == {p.content_hash for p in refused}


def test_a_chunk_stays_under_asyncpgs_argument_limit() -> None:
    assert score._IN_CHUNK + 1 < 32_767  # the profile id is one more argument


# --------------------------------------------------------------------------
# What the digest covers
# --------------------------------------------------------------------------


def test_filter_inputs_are_every_profile_field_the_filters_read() -> None:
    source = (MATCHING / "filters.py").read_text()

    assert set(re.findall(r"\bprofile\.([a-z_]+)", source)) == set(FILTER_INPUTS)


def _matching_imports(module: str) -> set[str]:
    tree = ast.parse((MATCHING / f"{module}.py").read_text())
    found = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("packages.matching.")
        ):
            found.add(node.module.removeprefix("packages.matching."))
    return found


def test_filter_modules_are_every_matching_module_the_filters_reach() -> None:
    reached, pending = set(), ["filters"]
    while pending:
        module = pending.pop()
        if module in reached:
            continue
        reached.add(module)
        pending.extend(_matching_imports(module))

    assert reached == set(FILTER_MODULES)


async def test_the_digest_uses_the_seniority_actually_applied(db_session) -> None:
    profile = await _profile(db_session)

    assert filters_digest(profile, target_seniority="senior") != filters_digest(profile)
    assert filters_digest(profile, target_seniority=profile.target_seniority) == filters_digest(
        profile
    )


# --------------------------------------------------------------------------
# What it must not do
# --------------------------------------------------------------------------


async def test_a_refused_posting_is_still_unseen_for_labelling(db_session) -> None:
    """`_unseen` is "no Match row": the stream that can measure what the filters drop."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=ABROAD, hours_old=1)
    await _pass(db_session, profile)

    batch = await next_batch(db_session, profile.id, size=10)

    assert any(c.posting.id == posting.id and c.stream is Stream.UNSEEN for c in batch)


# --------------------------------------------------------------------------
# A match is scored again when the text it was scored from changes
# --------------------------------------------------------------------------
#
# `postings_needing_scoring` took only postings with no `Match` row, so a posting
# scored on its title alone (Workday, Oracle and Rippling lists carry no
# description) kept that score after its text arrived. On 2026-11-30 two backfills
# left 287 matches scored before their text; rescored, 11 failed a hard filter
# their new text revealed, and the 276 kept had no body similarity in their score.


async def _match(db_session, profile: Profile, posting: Posting) -> Match | None:
    return await db_session.scalar(
        select(Match).where(Match.profile_id == profile.id, Match.posting_id == posting.id)
    )


async def _new_text(db_session, posting: Posting, text: str, content_hash: str) -> None:
    posting.description_raw = text
    posting.content_hash = content_hash
    await db_session.flush()


async def test_a_match_records_the_text_it_was_scored_from(db_session) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=IN_AREA, hours_old=1)

    await _pass(db_session, profile)

    match = await _match(db_session, profile, posting)
    assert match is not None
    assert match.content_hash == posting.content_hash


async def test_an_unchanged_match_is_not_taken_again(db_session) -> None:
    profile = await _profile(db_session)
    await _posting(db_session, 1, location=IN_AREA, hours_old=1)
    await _pass(db_session, profile)

    assert await postings_needing_scoring(db_session, profile, limit=5) == []


async def test_a_matched_posting_whose_text_arrives_is_scored_again(db_session) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=IN_AREA, hours_old=1)
    posting.description_raw = None
    await db_session.flush()
    await _pass(db_session, profile)
    before = await _match(db_session, profile, posting)
    assert before is not None
    match_id, title_only = before.id, before.score

    await _new_text(db_session, posting, "python django postgres services at scale", "arrived")

    assert _ids(await _pass(db_session, profile)) == [posting.id]
    after = await _match(db_session, profile, posting)
    assert after is not None and after.id == match_id
    assert after.content_hash == "arrived"
    assert after.score != title_only
    assert await postings_needing_scoring(db_session, profile, limit=5) == []


async def test_a_match_whose_new_text_is_refused_is_withdrawn(db_session) -> None:
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=IN_AREA, hours_old=1)
    await _pass(db_session, profile)

    posting.location = ABROAD
    await _new_text(db_session, posting, "python django postgres in Berlin", "moved")
    await _pass(db_session, profile)

    assert await _match(db_session, profile, posting) is None
    assert [c.content_hash for c in await _checks(db_session, profile)] == ["moved"]


async def test_a_decided_match_whose_new_text_is_refused_is_not_taken_every_pass(
    db_session,
) -> None:
    """The owner's swipe keeps the row, so the refusal record is what moves past it."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=IN_AREA, hours_old=1)
    await _pass(db_session, profile)
    match = await _match(db_session, profile, posting)
    assert match is not None
    match.decision = "interested"

    posting.location = ABROAD
    await _new_text(db_session, posting, "python django postgres in Berlin", "moved")
    await _pass(db_session, profile)

    kept = await _match(db_session, profile, posting)
    assert kept is not None and kept.decision == "interested"
    assert await postings_needing_scoring(db_session, profile, limit=5) == []


async def test_a_match_from_before_hashes_were_kept_is_scored_once(db_session) -> None:
    """Rows written before the column existed carry NULL: unknown, so scored again once."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=IN_AREA, hours_old=1)
    await _pass(db_session, profile)
    match = await _match(db_session, profile, posting)
    assert match is not None
    match.content_hash = None
    await db_session.flush()

    assert _ids(await _pass(db_session, profile)) == [posting.id]

    assert match.content_hash == posting.content_hash
    assert await postings_needing_scoring(db_session, profile, limit=5) == []


async def test_a_matched_posting_with_no_content_hash_is_not_taken_every_pass(
    db_session,
) -> None:
    """Nothing could say it changed, so a match on it stands, as every match did before."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=IN_AREA, hours_old=1, content_hash=None)
    await _pass(db_session, profile)
    assert await _match(db_session, profile, posting) is not None

    assert await postings_needing_scoring(db_session, profile, limit=5) == []


async def test_a_decided_match_whose_posting_loses_its_hash_is_not_taken_every_pass(
    db_session,
) -> None:
    """A refusal with no hash is never recorded, so only the guard keeps it out."""
    profile = await _profile(db_session)
    posting = await _posting(db_session, 1, location=IN_AREA, hours_old=1)
    await _pass(db_session, profile)
    match = await _match(db_session, profile, posting)
    assert match is not None
    match.decision = "interested"
    posting.location = ABROAD
    posting.content_hash = None
    await db_session.flush()

    assert await postings_needing_scoring(db_session, profile, limit=5) == []
