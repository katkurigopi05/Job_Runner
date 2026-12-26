"""One crawl cycle: poll each company, emit only what changed.

Change detection is the whole point. Career boards are mostly static between
polls, so a cycle that re-emitted every posting each run would flood matching
and the review queue with work that is not new. Two hashes guard against that:

- **Board-level** — if the whole response is byte-identical to last time,
  nothing on that board changed and no postings are parsed at all.
- **Posting-level** — a board that changed usually changed in one posting, so
  each is hashed separately and only genuinely new or edited ones are emitted.

Gate 5 asks that a second run emits zero postings. That falls out of this.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import structlog
from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting, company_board_identity
from packages.core.posting_identity import (
    ADOPTABLE_SOURCES,
    MANUAL_SOURCE,
    dice_detail_key,
    employer_job_key,
    hand_added_by_link,
    lock_posting_identities,
    postings_by_dice_detail_key,
    postings_by_employer_key,
)
from packages.core.queue import ClaimOwnershipLost
from packages.crawler import handoff
from packages.crawler.extract import CompanySeed, ExtractedPosting, extractor_for, posting_hash
from packages.crawler.fetch import Blocked, PoliteFetcher, content_hash

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

log = structlog.get_logger(__name__)

#: Called with each company's outcome as the cycle produces it. The `Company`
#: is `None` when the seed never reached the registry — see `crawl_company`.
ResultHook = Callable[["Company | None", "CompanyResult"], Awaitable[None]]


@dataclass
class CompanyResult:
    company: str
    fetched: bool = False
    new_postings: int = 0
    updated_postings: int = 0
    closed_postings: int = 0
    #: Postings that were closed and are listed again unchanged. Counted
    #: apart from `updated` because nothing about them changed — there is
    #: nothing to re-embed, only a feed to correct.
    reopened_postings: int = 0
    skipped_reason: str | None = None
    error: str | None = None
    waited_seconds: float = 0.0
    #: Set when the board fetched and parsed to nothing while we still hold
    #: open postings for it. Almost always a broken extractor, not an empty
    #: board, so nothing is closed and this is surfaced instead.
    suspect_parse: bool = False
    #: robots.txt said no, as opposed to any other reason for skipping.
    #:
    #: A separate flag rather than reading `skipped_reason`, which carries
    #: three unrelated outcomes — "not due yet", "no extractor for X", and the
    #: text of a `Blocked`. Telling them apart by substring works until a
    #: reason is reworded, and the caller that gets it wrong here is the one
    #: deciding how long to back a host off.
    blocked: bool = False
    #: True when the board answered but was byte-identical to last time. The
    #: cycle did its job; there was simply nothing new.
    unchanged: bool = False
    #: Ids of the postings a downstream stage would have to look at again.
    #: Carried so matching can work from what changed rather than re-reading
    #: every open posting in the database.
    changed_posting_ids: list[uuid.UUID] = field(default_factory=list)

    @property
    def emitted(self) -> int:
        return self.new_postings + self.updated_postings

    @property
    def status(self) -> str:
        """One word for what happened, for `CompanyCrawlState.last_status`."""
        if self.error:
            return "error"
        if self.blocked:
            return "blocked"
        if self.suspect_parse:
            return "suspect"
        if self.skipped_reason:
            return "skipped"
        if self.unchanged:
            return "unchanged"
        return "ok"


@dataclass
class CrawlReport:
    results: list[CompanyResult] = field(default_factory=list)

    @property
    def emitted(self) -> int:
        return sum(r.emitted for r in self.results)

    @property
    def fetched(self) -> int:
        return sum(1 for r in self.results if r.fetched)

    @property
    def blocked(self) -> list[str]:
        return [r.company for r in self.results if r.skipped_reason]

    @property
    def failed(self) -> list[str]:
        return [r.company for r in self.results if r.error]

    @property
    def suspect(self) -> list[str]:
        """Boards that parsed to nothing while holding open postings."""
        return [r.company for r in self.results if r.suspect_parse]

    def summary(self) -> str:
        summary = (
            f"{self.fetched} boards fetched, {self.emitted} postings emitted, "
            f"{len(self.blocked)} skipped, {len(self.failed)} failed"
        )
        if self.suspect:
            summary += f", {len(self.suspect)} suspect ({', '.join(self.suspect)})"
        failures = [f"{result.company}: {result.error}" for result in self.results if result.error]
        return f"{summary} [{'; '.join(failures)}]" if failures else summary


#: Company columns the seed file owns, in `_seed_values` order.
_SEED_FIELDS = ("domain", "careers_url", "ats_type", "slug", "poll_interval_s")


def _seed_values(seed: CompanySeed) -> tuple[Any, ...]:
    # The slug is written every cycle so the row can name its own board. Until
    # then it lived only in the seed file, which is fine while a cycle is one
    # pass over that file and every call already holds the `CompanySeed` —
    # and useless to anything handed a company id instead.
    return (seed.domain, seed.careers_url, seed.ats, seed.slug, seed.poll_interval_s)


async def upsert_company(session: AsyncSession, seed: CompanySeed) -> Company:
    """Find or create the Company row for a seed entry, without locking it.

    An existing row is only read. Locking it here held it — and, when a seed
    value had changed, the UPDATE applying it — across the whole board fetch,
    so an owner's careers correction waited on HTTP. `_seed_write_gate` locks
    the row after the fetch and applies the seed then.
    """
    company = await session.scalar(select(Company).where(Company.name == seed.name))
    if company is None:
        # Invisible to every other session until commit, so nobody waits on it.
        company = Company(name=seed.name)
        for name, value in zip(_SEED_FIELDS, _seed_values(seed), strict=True):
            setattr(company, name, value)
        session.add(company)
        await session.flush()
    return company


def _seed_write_gate(
    session: AsyncSession, company: Company, seed: CompanySeed
) -> Callable[[], Awaitable[None]]:
    """Lock the row once the board is fetched, then apply the seed.

    The legacy cycle's copy of `crawl_company_job`'s `lock_current_board`:
    the row is re-read under `FOR UPDATE` with `populate_existing`, and if its
    board or verification moved since `upsert_company` read it — an owner
    correction landed during the fetch — `CrawlBoardChanged` stops every
    write. A seed field is applied only if nobody else changed it meanwhile,
    and never over a careers correction. Idempotent.
    """
    board = company_board_identity(company)
    verified_at = company.source_verified_at
    seen = tuple(getattr(company, name) for name in _SEED_FIELDS)
    locked = False

    async def lock_and_apply_seed() -> None:
        nonlocal locked
        if locked:
            return
        current = await session.get(
            Company, company.id, with_for_update=True, populate_existing=True
        )
        if (
            current is None
            or company_board_identity(current) != board
            or current.source_verified_at != verified_at
        ):
            raise CrawlBoardChanged
        locked = True
        if current.source_evidence.get("method") == "careers_correction":
            return
        for name, was, value in zip(_SEED_FIELDS, seen, _seed_values(seed), strict=True):
            if getattr(current, name) == was:
                setattr(current, name, value)
        await session.flush()

    return lock_and_apply_seed


def is_due(company: Company, *, now: datetime | None = None) -> bool:
    """Whether this company's poll interval has elapsed."""
    if company.last_polled_at is None:
        return True
    current = now or datetime.now(UTC)
    last = company.last_polled_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return (current - last).total_seconds() >= company.poll_interval_s


@dataclass
class StoreResult:
    """What one board's postings did, by id rather than by count.

    Counts are what a report needs; ids are what the next stage needs.
    `handle_crawl` re-embeds and re-scores every open posting whenever a cycle
    emits anything, which is affordable at 29 companies and is the whole cost
    of a cycle at 3,500. It cannot do better than that while the crawler only
    says *how many* postings changed.
    """

    new: list[uuid.UUID] = field(default_factory=list)
    updated: list[uuid.UUID] = field(default_factory=list)
    #: Postings that were closed and are listed again, byte for byte as
    #: before. Not `updated`: nothing about them changed, so there is nothing
    #: to re-embed — but they are open again and the feed has to say so.
    reopened: list[uuid.UUID] = field(default_factory=list)
    #: Listed postings not stored because they are older than
    #: `Settings.posting_max_age_days` and were not already held.
    too_old: int = 0
    #: Listed postings not stored because every office they list is abroad
    #: (`locality.wholly_abroad`) while `Settings.search_us_only` is on, and
    #: they were not already held.
    abroad: int = 0
    #: New postings positively outside the configured search area, when opted in.
    outside_area: int = 0

    @property
    def changed(self) -> list[uuid.UUID]:
        """Everything a downstream stage would have to look at again."""
        return [*self.new, *self.updated]


#: Columns `matching/requirements.py` fills, written only when the text changed.
_REQUIREMENT_COLUMNS = (
    "salary_min",
    "salary_max",
    "salary_currency",
    "salary_period",
    "requirements_json",
    "requirements_version",
    "requirements_extracted_at",
)


def _requirement_columns(
    description: str | None, now: datetime, *, needed: bool
) -> dict[str, object]:
    """Structured pay, skills and education for one posting, or placeholders."""
    if not needed:
        return dict.fromkeys(_REQUIREMENT_COLUMNS)
    from packages.matching.requirements import EXTRACTOR_VERSION, extract

    reading = extract(description)
    pay = reading.compensation
    return {
        "salary_min": pay.minimum if pay else None,
        "salary_max": pay.maximum if pay else None,
        "salary_currency": pay.currency if pay else None,
        "salary_period": pay.period if pay else None,
        "requirements_json": reading.as_json(),
        "requirements_version": EXTRACTOR_VERSION,
        "requirements_extracted_at": now,
    }


def _aware(value: datetime) -> datetime:
    """`value` with a timezone. A naive one is read as UTC, as the extractors write."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def _store(
    session: AsyncSession,
    company: Company,
    extracted: list[ExtractedPosting],
    *,
    now: datetime | None = None,
    max_age_days: int | None = None,
    us_only: bool | None = None,
    partial: bool = False,
) -> StoreResult:
    """Upsert a board's postings in one statement, returning what changed.

    Three things happen here that did not before.

    **Every sighting is recorded, not only the changes.** A posting whose
    content is identical used to be skipped entirely, so `last_seen_at` is
    written for all of them. That is what makes "still listed" a fact rather
    than an inference from `_close_missing`'s set difference.

    **A posting that reappears is open again even if nothing about it
    changed.** The old code cleared `closed_at` inside the branch it took only
    when the hash differed, so a posting that was closed and then relisted
    unchanged — a requisition put on hold and resumed, which is the ordinary
    case — stayed closed forever, invisible to matching, with the board saying
    plainly that it was open.

    **The read is narrow.** Classifying used to load whole `Posting` objects
    for the company, including `description_raw` and a 384-dimension vector
    per row, to compare a hash. The posting identifiers and small change-tracking
    fields suffice.
    """
    current = now or datetime.now(UTC)
    result = StoreResult()
    if not extracted:
        return result

    # A board that lists the same id twice would otherwise take the cycle
    # down: Postgres refuses an `ON CONFLICT DO UPDATE` whose VALUES touch one
    # row twice ("cannot affect row a second time"), and it refuses the whole
    # statement, so one malformed board would cost every posting in it. The
    # last listing wins, which is the one a sequential read would have left in
    # place.
    deduped = {item.external_id: item for item in extracted}
    if len(deduped) != len(extracted):
        log.warning(
            "board_listed_a_posting_twice",
            company=company.name,
            listed=len(extracted),
            distinct=len(deduped),
        )
    extracted = list(deduped.values())
    employer_keys = {item.external_id: employer_job_key(item.url) for item in extracted}
    dice_keys = {item.external_id: dice_detail_key(item.url) for item in extracted}
    identity_keys = {
        external_id: employer_keys[external_id] or dice_key
        for external_id, dice_key in dice_keys.items()
    }
    urls = {item.external_id: item.url for item in extracted}
    has_identity_key = any(identity_keys.values())
    if has_identity_key:
        await lock_posting_identities(session)
    by_link = await hand_added_by_link(session, urls)
    if by_link and not has_identity_key:
        # Locked only on a hit, so boards whose links carry no key do not queue
        # behind each other; read again, as another crawl may have taken it.
        await lock_posting_identities(session)
        by_link = await hand_added_by_link(session, urls)
    from packages.crawler import leads

    await leads.adopt(session, company, extracted)
    owners = await postings_by_employer_key(session, {key for key in employer_keys.values() if key})
    owners.update(
        await postings_by_dice_detail_key(session, {key for key in dice_keys.values() if key})
    )

    # Adopt Dice-first and hand-added rows before the normal upsert reads the
    # board's rows. The employer identity takes over the board bookkeeping; the source
    # reference and ats_type continue to identify where the job first arrived.
    existing_ids = (
        set(
            await session.scalars(
                select(Posting.external_id).where(
                    Posting.company_id == company.id,
                    Posting.external_id.in_(
                        [
                            external_id
                            for external_id, key in identity_keys.items()
                            if key is not None or external_id in by_link
                        ]
                    ),
                )
            )
        )
        if has_identity_key or by_link
        else set()
    )
    accepted = []
    key_writers: dict[str, str] = {}
    for external_id in sorted(value for value in existing_ids if value is not None):
        if external_id and (key := identity_keys[external_id]) is not None and key not in owners:
            key_writers.setdefault(key, external_id)
    adopted = False
    for item in extracted:
        key = identity_keys[item.external_id]
        owner = owners.get(key) if key is not None else None
        linked = by_link.get(item.external_id)
        if owner is None and linked is not None and linked.company_id is None:
            owner = linked
        if item.external_id in existing_ids or (key is None and owner is None):
            accepted.append(item)
        elif owner is None and key is not None and key not in key_writers:
            accepted.append(item)
            key_writers[key] = item.external_id
        elif owner is not None and owner.ats_type in ADOPTABLE_SOURCES and owner.company_id is None:
            owner.company_id = company.id
            owner.external_id = item.external_id
            accepted.append(item)
            adopted = True
        elif owner is not None and owner.company_id != company.id:
            # A posting is unique per company, so a row held elsewhere never
            # hides this one. That row keeps the key; this one is stored without.
            accepted.append(item)
    if adopted:
        await session.flush()
    extracted = accepted
    if not extracted:
        return result

    # The lookup uses the `company_id` index. The embeddings and
    # descriptions this used to pull back were never looked at.
    from packages.matching.location_fields import has_work_arrangement_conflict

    rows = await session.execute(
        select(
            Posting.id,
            Posting.external_id,
            Posting.content_hash,
            Posting.closed_at,
            Posting.work_arrangement,
            Posting.locations_json,
            Posting.employment_type,
        ).where(Posting.company_id == company.id)
    )
    existing = {row.external_id: row for row in rows if row.external_id}
    if partial:
        for index, item in enumerate(extracted):
            if (held_row := existing.get(item.external_id)) is None:
                continue
            updates: dict[str, Any] = {}
            if item.work_arrangement is None and not item.work_arrangement_conflict:
                if held_row.work_arrangement is not None:
                    updates["work_arrangement"] = held_row.work_arrangement
                elif has_work_arrangement_conflict(held_row.locations_json):
                    updates["work_arrangement_conflict"] = True
            if item.employment_type is None and held_row.employment_type is not None:
                updates["employment_type"] = held_row.employment_type
            if updates:
                carried = item.model_copy(update=updates)
                carried.content_hash = posting_hash(carried)
                extracted[index] = carried

    # A listing recorded as another listing of a posting is not stored again
    # (owner, 2026-12-07: one row per post). It is noted as still listed, so the
    # posting stays open on it, and nothing else (`copies.py`).
    from packages.crawler import copies

    held = await copies.held(session, company.id)
    listed_copies = [
        item for item in extracted if item.external_id not in existing and item.external_id in held
    ]
    if listed_copies:
        await copies.stamp(session, held, listed_copies, current)
        extracted = [item for item in extracted if item not in listed_copies]
        if not extracted:
            await session.flush()
            return result

    # Too old to keep, unless already held (`Settings.posting_max_age_days`).
    # Only a new row is filtered: one already held must still be stamped as
    # seen below, or `_close_missing` would close a posting that is listed.
    # A listing at least as old as the limit is too old: Workday's "Posted 30+
    # Days Ago" under a 30-day limit was stored without text, read by the
    # backfill, deleted by the prune, and stored again by the next crawl.
    if max_age_days is None:
        from packages.core.config import get_settings

        max_age_days = get_settings().posting_max_age_days
    if max_age_days > 0:
        cutoff = current - timedelta(days=max_age_days)
        kept = [
            item
            for item in extracted
            if item.external_id in existing
            or (
                (item.minimum_age_days is None or item.minimum_age_days < max_age_days)
                and (item.published_at is None or _aware(item.published_at) >= cutoff)
            )
        ]
        result.too_old = len(extracted) - len(kept)
        if result.too_old:
            log.info(
                "old_postings_not_stored",
                company=company.name,
                skipped=result.too_old,
                max_age_days=max_age_days,
            )
        extracted = kept
        if not extracted:
            return result

    # Wholly abroad, unless already held (`Settings.search_us_only`). The
    # search area hides these from the feed anyway; storing them cost an
    # embedding each and, on a worldwide board, most of the table. The same
    # exception as the age rule: a held posting is still stamped as seen.
    from packages.matching.location_fields import normalize, wholly_foreign

    location_fields = {
        item.external_id: normalize(
            item.location,
            title=item.title,
            description=item.description_raw,
            source_locations=item.source_locations,
            work_arrangement_conflict=item.work_arrangement_conflict,
        )
        for item in extracted
    }
    if us_only is None:
        from packages.core.config import get_settings

        us_only = get_settings().search_us_only
    if us_only:
        domestic = [
            item
            for item in extracted
            if item.external_id in existing or not wholly_foreign(location_fields[item.external_id])
        ]
        result.abroad = len(extracted) - len(domestic)
        if result.abroad:
            log.info("abroad_postings_not_stored", company=company.name, skipped=result.abroad)
        extracted = domestic
        if not extracted:
            return result

    from packages.core.config import get_settings
    from packages.matching.locality import Locality, area_exclusion, locality_of
    from packages.matching.location_fields import office_facts

    settings = get_settings()
    if us_only and settings.crawler_store_search_area_only:
        admitted = []
        for item in extracted:
            reading = location_fields[item.external_id]
            offices = office_facts(reading["locations_json"])
            # Search can hide a mixed known/unknown location. Admission must
            # retain it: the unknown office could be in the owner's area.
            uncertain = not offices or any(
                country is None and locality_of(raw) in {Locality.UNKNOWN, Locality.UNPLACED}
                for raw, country, _, _ in offices
            )
            if (
                item.external_id in existing
                or uncertain
                or area_exclusion(
                    item.location,
                    title=item.title,
                    description=item.description_raw,
                    remote_outside_california=settings.search_remote_outside_california,
                    allow_unknown_location=True,
                    country_code=reading["country_code"],
                    state_code=reading["state_code"],
                    is_remote=reading["is_remote"],
                    offices=offices,
                )
                is None
            ):
                admitted.append(item)
        result.outside_area = len(extracted) - len(admitted)
        if result.outside_area:
            log.info(
                "outside_area_postings_not_stored",
                company=company.name,
                skipped=result.outside_area,
            )
        extracted = admitted
        if not extracted:
            return result

    values = [
        {
            "company_id": company.id,
            "ats_type": item.ats_type,
            "work_arrangement": item.work_arrangement,
            "employment_type": item.employment_type,
            "external_id": item.external_id,
            "employer_job_key": (
                key
                if (key := employer_keys[item.external_id]) is not None
                and key_writers.get(key) == item.external_id
                else None
            ),
            "url": item.url,
            "title": item.title,
            "location": item.location,
            "listed_location": item.listed_location,
            **location_fields[item.external_id],
            "description_raw": leads.stored_text(item),
            "published_at": item.published_at,
            "content_hash": item.content_hash,
            "first_seen_at": current,
            "last_seen_at": current,
            # Read only for text this row has not been read from before. An
            # unchanged posting's values here are placeholders the update set
            # below discards, so a quiet board costs no extraction at all.
            **_requirement_columns(
                item.description_raw,
                current,
                needed=(previous := existing.get(item.external_id)) is None
                or previous.content_hash != item.content_hash,
            ),
        }
        for item in extracted
    ]

    # What the edited postings said *before* this upsert, for a baseline
    # version. Read first because the statement below overwrites it.
    edited = {
        previous.id: (previous.content_hash, item)
        for item in extracted
        if (previous := existing.get(item.external_id)) is not None
        and previous.content_hash != item.content_hash
    }
    baselines = await _unversioned_baselines(session, list(edited))
    unchanged_text = await _same_description(session, edited)

    # In batches: one statement binds every column of every row, and asyncpg
    # refuses more than 32,767 parameters. A 2,000-posting Workday board is
    # about 34,000.
    rows_per_statement = max(1, ASYNCPG_PARAMETER_LIMIT // len(values[0]))
    for first in range(0, len(values), rows_per_statement):
        await session.execute(_upsert_statement(values[first : first + rows_per_statement]))

    for item in extracted:
        previous = existing.get(item.external_id)
        if previous is None:
            continue
        if previous.content_hash != item.content_hash:
            result.updated.append(previous.id)
        elif previous.closed_at is not None:
            result.reopened.append(previous.id)

    # New rows have no id until the insert lands, so they are read back rather
    # than guessed at.
    new_ids: dict[str, uuid.UUID] = {}
    new_external_ids = [item.external_id for item in extracted if item.external_id not in existing]
    if new_external_ids:
        inserted = await session.execute(
            select(Posting.id, Posting.external_id).where(
                Posting.company_id == company.id,
                Posting.external_id.in_(new_external_ids),
            )
        )
        new_ids = {external_id: posting_id for posting_id, external_id in inserted.all()}
        result.new = list(new_ids.values())

    await _record_versions(session, values, existing, new_ids, baselines, current)
    await _keep_chunks(session, unchanged_text)

    # A posting whose text now repeats another open one word for word becomes
    # that posting's copy, whether it is new here or its text was just read.
    folded = (
        await copies.fold(session, company.id, [*result.new, *result.updated, *result.reopened])
    ).folded
    if folded:
        result.new = [i for i in result.new if i not in folded]
        result.updated = [i for i in result.updated if i not in folded]
        result.reopened = [i for i in result.reopened if i not in folded]

    from packages.matching.canonical import assign

    await assign(session, [*result.new, *result.updated])

    # The skill graph's links come from the text just read, so they change
    # with it, in the same transaction (`matching/skill_links.py`).
    from packages.matching.skill_links import link_postings

    await link_postings(session, [*result.new, *result.updated])

    await session.flush()
    return result


#: The most parameters asyncpg binds in one statement.
ASYNCPG_PARAMETER_LIMIT = 32767


async def _same_description(
    session: AsyncSession, edited: dict[uuid.UUID, tuple[str | None, ExtractedPosting]]
) -> list[dict[str, object]]:
    """Edited postings whose description reads the same: (id, old hash, new hash).

    A chunk is cut from the normalized description alone, so an edit to the
    title, the location or the board's office facts leaves every chunk and its
    vectors right. Read before the upsert overwrites the old text.
    """
    if not edited:
        return []
    from packages.matching.chunks import normalize

    ids = list(edited)
    before: dict[uuid.UUID, tuple[str | None, str | None]] = {}
    for first in range(0, len(ids), ASYNCPG_PARAMETER_LIMIT):
        rows = await session.execute(
            select(Posting.id, Posting.content_hash, Posting.description_raw).where(
                Posting.id.in_(ids[first : first + ASYNCPG_PARAMETER_LIMIT])
            )
        )
        before.update({row.id: (row.content_hash, row.description_raw) for row in rows})
    moves: list[dict[str, object]] = []
    for posting_id, (old_hash, item) in edited.items():
        stored_hash, old = before.get(posting_id, (None, None))
        new = item.description_raw
        # Read with its hash: another worker may have edited the posting since
        # `existing` was read, and then this text is not what the chunks at
        # `old_hash` were cut from.
        if stored_hash != old_hash:
            continue
        if old and new and old.strip() and normalize(old) == normalize(new):
            moves.append({"posting": posting_id, "old": old_hash, "new": item.content_hash})
    return moves


async def _keep_chunks(session: AsyncSession, moves: list[dict[str, object]]) -> None:
    """Move chunks cut from the replaced version to the new hash; older ones stay stale."""
    if not moves:
        return
    from sqlalchemy import Table, bindparam

    from packages.core.models_chunks import PostingChunk

    table = cast(Table, PostingChunk.__table__)
    await session.execute(
        update(table)
        .where(table.c.posting_id == bindparam("posting"), table.c.content_hash == bindparam("old"))
        .values(content_hash=bindparam("new")),
        moves,
    )


def _upsert_statement(values: list[dict[str, object]]) -> Any:
    """Insert these postings, or refresh the ones the board listed before.

    `first_seen_at` is absent from the update set on purpose: it is when we
    noticed the posting, and a posting we notice again was not born again.
    """
    statement = pg_insert(Posting).values(values)
    changed = Posting.content_hash.is_distinct_from(statement.excluded.content_hash)
    statement = statement.on_conflict_do_update(
        constraint="uq_postings_company_external_id",
        set_={
            # Always: the board listed it just now, and it is open whatever we
            # believed a moment ago.
            "last_seen_at": statement.excluded.last_seen_at,
            "closed_at": None,
            # Small columns, written unconditionally. `url` is deliberately
            # among them: `posting_hash` covers title, location and body but
            # not the link, so a posting that moved used to keep the old URL
            # indefinitely — the apply pipeline would follow a dead link and
            # report the posting closed.
            "url": statement.excluded.url,
            "employer_job_key": func.coalesce(
                statement.excluded.employer_job_key, Posting.employer_job_key
            ),
            "title": statement.excluded.title,
            "location": statement.excluded.location,
            "listed_location": statement.excluded.listed_location,
            **{
                column: getattr(statement.excluded, column)
                for column in (
                    "country_code",
                    "state_code",
                    "is_remote",
                    "locations_json",
                    "location_version",
                )
            },
            "work_arrangement": statement.excluded.work_arrangement,
            "employment_type": statement.excluded.employment_type,
            "content_hash": statement.excluded.content_hash,
            # A board that stops reporting a date must not erase the one we
            # already have; `published_at` is the only evidence that
            # `poll_interval_s` is set sensibly.
            "published_at": func.coalesce(statement.excluded.published_at, Posting.published_at),
            # Guarded, unlike the rest. A job description is large enough to
            # be stored out of line, and assigning it its own current value
            # still rewrites it. Every other column here is a few bytes.
            "description_raw": case(
                (changed, statement.excluded.description_raw), else_=Posting.description_raw
            ),
            # An edited posting's vector describes text it no longer contains,
            # so it is dropped along with the text it was made from.
            #
            # `embed_postings` re-embeds a posting whose vector is missing or
            # whose stamps are from another model or corpus revision — and an
            # edit changes none of those. So a requisition rewritten from a
            # Python role into a Rust one kept the vector for the Python one:
            # measured, not supposed. Cosine against it does not fail, it
            # returns a plausible number, and the feed ranks by it.
            #
            # Clearing it here rather than re-embedding here on purpose.
            # Embedding wants the corpus statistics and the crawler has no
            # business holding them; a NULL vector is a fact the next matching
            # pass already knows how to act on.
            "description_embedding": case((changed, None), else_=Posting.description_embedding),
            "embedding_model": case((changed, None), else_=Posting.embedding_model),
            "embedding_revision": case((changed, None), else_=Posting.embedding_revision),
            # Same guard as the description they were read from: an edited
            # posting is re-read, an unchanged one keeps what it had.
            **{
                column: case(
                    (changed, getattr(statement.excluded, column)), else_=getattr(Posting, column)
                )
                for column in _REQUIREMENT_COLUMNS
            },
        },
    )
    return statement


async def _unversioned_baselines(
    session: AsyncSession, posting_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[dict[str, object], datetime]]:
    """The stored state of edited postings that have no version yet.

    A posting stored before versions existed has no record of what it said. The
    first time it changes, its current row *is* that record, so it is kept as
    version 1 before the edit becomes version 2 — otherwise the first change a
    person would want to see is the one change with nothing to compare against.

    A hand-added job's text is the owner's and is stored nowhere else, so its
    version keeps it, with the pay and skills read from it.
    """
    if not posting_ids:
        return {}
    from packages.core.models_jobs import PostingVersion
    from packages.matching.versions import PASTED_TEXT_KEY, SNAPSHOT_FIELDS

    versioned = set(
        (
            await session.scalars(
                select(PostingVersion.posting_id)
                .where(PostingVersion.posting_id.in_(posting_ids))
                .distinct()
            )
        ).all()
    )
    pending = [posting_id for posting_id in posting_ids if posting_id not in versioned]
    if not pending:
        return {}
    columns = [getattr(Posting, name) for name in SNAPSHOT_FIELDS]
    rows = await session.execute(
        select(
            Posting.id,
            Posting.first_seen_at,
            # Only the owner's own text is read; a board's is large and unused.
            case((Posting.ats_type == MANUAL_SOURCE, Posting.description_raw)).label("pasted"),
            *columns,
        ).where(Posting.id.in_(pending))
    )
    baselines: dict[uuid.UUID, tuple[dict[str, object], datetime]] = {}
    for row in rows:
        state: dict[str, object] = {name: getattr(row, name) for name in SNAPSHOT_FIELDS}
        if row.pasted:
            reading = _requirement_columns(row.pasted, row.first_seen_at, needed=True)
            requirements = cast("dict[str, Any]", reading["requirements_json"])
            state = {
                **state,
                **{name: reading[name] for name in SNAPSHOT_FIELDS if name in reading},
                "requirements_json": {**requirements, PASTED_TEXT_KEY: row.pasted},
            }
        baselines[row.id] = (state, row.first_seen_at)
    return baselines


async def _record_versions(
    session: AsyncSession,
    values: list[dict[str, object]],
    existing: dict[str, Any],
    new_ids: dict[str, uuid.UUID],
    baselines: dict[uuid.UUID, tuple[dict[str, object], datetime]],
    now: datetime,
) -> None:
    """One version for every new or edited posting; none for an unchanged one."""
    from packages.matching.versions import record

    captures: list[tuple[uuid.UUID, dict[str, object], datetime]] = []
    for row in values:
        external_id = str(row["external_id"])
        previous = existing.get(external_id)
        if previous is None:
            if external_id in new_ids:
                captures.append((new_ids[external_id], row, now))
            continue
        if previous.content_hash == row["content_hash"]:
            continue
        if previous.id in baselines:
            state, seen = baselines[previous.id]
            captures.append((previous.id, state, seen))
        captures.append((previous.id, row, now))
    await record(session, captures)


async def _close_missing(
    session: AsyncSession,
    company: Company,
    extracted: list[ExtractedPosting],
    *,
    seen_at: datetime,
    confirmed_empty: bool = False,
) -> tuple[int, bool]:
    """Mark postings the board no longer lists as closed.

    Returns `(closed, suspect)`. A board that fetched cleanly and parsed to
    *nothing* without an explicit empty state while we still hold open postings
    is refused: the far likelier
    explanation is that the extractor broke — the ATS changed its payload
    shape, or served a degraded response with a 200 — than that an employer
    closed every requisition between two polls.

    Getting this wrong is expensive and silent. Closing the whole set drops
    those postings out of the match feed with no error anywhere, and the next
    successful crawl re-creates them as new, so even the audit trail reads
    like normal churn. Declining to act costs one stale posting until the
    extractor is fixed; the alternative costs the feed.
    """
    open_count = await session.scalar(
        select(func.count())
        .select_from(Posting)
        .where(Posting.company_id == company.id, Posting.closed_at.is_(None))
    )

    if not extracted and open_count and not confirmed_empty:
        log.warning(
            "crawl_parse_yielded_nothing",
            company=company.name,
            open_postings=open_count,
            action="left open; extractor is the likely fault",
        )
        return 0, True

    # A posting whose own listing was withdrawn while a copy of it is still
    # listed takes that copy's id and link, through the ordinary store, rather
    # than closing with the job still open (`copies.take_over`).
    from packages.crawler import copies

    taken = await copies.take_over(session, company.id, extracted, seen_at)
    if taken:
        await _store(session, company, taken, now=seen_at)

    # One statement, and no `Posting` objects. This used to load every open
    # posting for the company — `description_raw` and a 384-dimension vector
    # per row — in order to write one timestamp on some of them.
    #
    # "Absent from the board" is read off `last_seen_at` rather than from a
    # `NOT IN` list of everything that *was* present. `_store` has just
    # stamped `seen_at` on every posting this response listed, so anything
    # still carrying an older stamp was not in it. That is the same question
    # asked the cheap way round: a board with 5,000 open roles would otherwise
    # put 5,000 ids into the statement to describe the handful that are gone.
    #
    # It is only sound because both halves share one timestamp, which is why
    # `seen_at` is a parameter here rather than a fresh `now()` — two clocks a
    # few milliseconds apart would close the entire board.
    #
    # `external_id IS NOT NULL` keeps the old loop's guard: a posting with no
    # external id cannot be matched against the board's list, so it cannot be
    # concluded to be absent from it.
    statement = (
        update(Posting)
        .where(
            Posting.company_id == company.id,
            Posting.closed_at.is_(None),
            Posting.external_id.is_not(None),
            (Posting.last_seen_at.is_(None)) | (Posting.last_seen_at < seen_at),
        )
        .values(closed_at=seen_at)
    )
    closed = await session.execute(statement)
    await session.flush()
    # `rowcount` is on `CursorResult`; `execute` is typed as returning the
    # `Result` base, which does not advertise it.
    return cast("CursorResult[Any]", closed).rowcount or 0, False


class CrawlBoardChanged(Exception):
    """The registry changed while this worker fetched the old board."""


async def _poll_company(
    session: AsyncSession,
    seed: CompanySeed,
    fetcher: PoliteFetcher,
    *,
    force: bool = False,
    company: Company | None = None,
    before_write: Callable[[], Awaitable[None]] | None = None,
) -> CompanyResult:
    """Poll one company. Does not commit."""
    if company is not None:
        return await _poll_board(
            session, seed, fetcher, company, force=force, before_write=before_write
        )

    if extractor_for(seed.ats) is None:
        return CompanyResult(company=seed.name, skipped_reason=f"no extractor for {seed.ats}")
    company = await upsert_company(session, seed)
    lock_and_apply_seed = _seed_write_gate(session, company, seed)
    board_seed = seed
    if company.source_evidence.get("method") == "careers_correction":
        board_seed = seed.model_copy(update={"ats": company.ats_type, "slug": company.slug})

    async def gate() -> None:
        await lock_and_apply_seed()
        if before_write is not None:
            await before_write()

    try:
        result = await _poll_board(
            session, board_seed, fetcher, company, force=force, before_write=gate
        )
        # Skipped and failed polls never reach the write gate; the seed still applies.
        await lock_and_apply_seed()
    except CrawlBoardChanged:
        return CompanyResult(company=seed.name, skipped_reason="active board changed")
    return result


async def _poll_board(
    session: AsyncSession,
    seed: CompanySeed,
    fetcher: PoliteFetcher,
    company: Company,
    *,
    force: bool,
    before_write: Callable[[], Awaitable[None]] | None,
) -> CompanyResult:
    """Poll `company`'s board. `before_write` runs after the fetch, before any write."""
    result = CompanyResult(company=seed.name)
    extractor = extractor_for(seed.ats)
    if extractor is None:
        result.skipped_reason = f"no extractor for {seed.ats}"
        return result

    if not force and not is_due(company):
        result.skipped_reason = "not due yet"
        return result

    try:
        url = extractor.board_url(seed.slug)
    except ValueError as exc:
        # A slug the extractor cannot turn into a URL. A registry problem, and
        # one that would otherwise surface as a fetch failure against a
        # nonsense address.
        result.skipped_reason = f"unusable slug: {exc}"
        return result

    collect = getattr(extractor, "collect", None)
    if collect is not None:
        hydrate = getattr(extractor, "hydrate", None)
        if getattr(extractor, "reads_it_families", False):
            collect = await _with_held_it(session, company, collect)
        return await _poll_paged(
            session, seed, fetcher, company, result, collect, hydrate, before_write
        )

    try:
        response = handoff.take(url) or await fetcher.fetch(url)
    except Blocked as exc:
        # Being told no is a normal outcome, not an error to work around.
        log.info("crawl_blocked", company=seed.name, reason=str(exc))
        result.skipped_reason = str(exc)
        result.blocked = True
        return result
    except Exception as exc:  # noqa: BLE001 - one bad host must not stop the cycle
        log.warning("crawl_fetch_failed", company=seed.name, error=type(exc).__name__)
        result.error = f"fetch failed: {type(exc).__name__}"
        return result

    if before_write is not None:
        await before_write()
    result.fetched = True
    result.waited_seconds = response.waited
    company.last_polled_at = datetime.now(UTC)

    if not response.ok:
        result.error = f"HTTP {response.status}"
        log.warning(
            "crawl_board_request_failed",
            company=seed.name,
            slug=seed.slug,
            url=url,
            status=response.status,
        )
        return result

    # Board-level short circuit: identical bytes means nothing to parse.
    if company.board_hash == response.content_hash:
        log.debug("board_unchanged", company=seed.name)
        result.unchanged = True
        return result

    extracted = extractor.parse(response.text, seed.slug)
    # One timestamp for both halves of the write. `_close_missing` decides
    # what is gone by comparing against exactly the stamp `_store` wrote, so
    # they cannot be allowed to read the clock separately.
    seen_at = datetime.now(UTC)
    stored = await _store(session, company, extracted, now=seen_at)
    result.new_postings = len(stored.new)
    result.updated_postings = len(stored.updated)
    result.reopened_postings = len(stored.reopened)
    result.changed_posting_ids = stored.changed
    result.closed_postings, result.suspect_parse = await _close_missing(
        session, company, extracted, seen_at=seen_at
    )

    # A suspect parse deliberately does not record the hash. Recording it
    # would make the next cycle short-circuit on "unchanged" and the warning
    # would never be raised again — the failure would go quiet, which is the
    # thing this is here to prevent.
    if not result.suspect_parse:
        company.board_hash = response.content_hash

    await session.flush()
    return result


async def _with_held_it(session: AsyncSession, company: Company, collect: Any) -> Any:
    """`collect` told which open IT postings we hold, so it may read IT families only.

    Unchanged when `CRAWLER_WORKDAY_IT_FAMILIES` is off (`workday_it`).
    """
    from functools import partial

    from packages.core.config import get_settings
    from packages.crawler.workday_it import held_it_ids

    if not get_settings().crawler_workday_it_families:
        return collect
    return partial(collect, held_it=await held_it_ids(session, company.id))


async def _poll_paged(
    session: AsyncSession,
    seed: CompanySeed,
    fetcher: PoliteFetcher,
    company: Company,
    result: CompanyResult,
    collect: Any,
    hydrate: Any = None,
    before_write: Callable[[], Awaitable[None]] | None = None,
) -> CompanyResult:
    """A board that takes several requests to read — see `crawler.details`.

    Kept apart from the single-request path rather than folded into it. The
    two differ in what a failure *means*: one failed request is one failed
    board, but one failed page leaves a partial list, and a partial list is
    exactly what `_close_missing` would read as "these postings have closed".
    So nothing here is stored unless every page arrived.
    """
    state = None
    try:
        pages = await collect(fetcher, seed.slug)
        if hydrate is not None:
            from packages.core.config import get_settings
            from packages.core.models import CompanyCrawlState
            from packages.matching.location_fields import has_work_arrangement_conflict

            # The listing itself has no description revision. Read our
            # current text once, reuse it, then spend a bounded detail budget.
            rows = (
                await session.execute(
                    select(
                        Posting.external_id,
                        Posting.url,
                        Posting.title,
                        Posting.location,
                        Posting.listed_location,
                        Posting.locations_json,
                        Posting.work_arrangement,
                        Posting.employment_type,
                        Posting.description_raw,
                        Posting.published_at,
                    ).where(Posting.company_id == company.id)
                )
            ).all()
            previous = {
                row.external_id: ExtractedPosting(
                    external_id=row.external_id,
                    url=row.url,
                    title=row.title,
                    location=row.location,
                    listed_location=row.listed_location,
                    source_locations=row.locations_json if row.listed_location is not None else [],
                    description_raw=row.description_raw,
                    published_at=row.published_at,
                    ats_type=seed.ats,
                    work_arrangement=row.work_arrangement,
                    work_arrangement_conflict=has_work_arrangement_conflict(row.locations_json),
                    employment_type=row.employment_type,
                )
                for row in rows
                if row.external_id is not None
            }
            state = await session.scalar(
                select(CompanyCrawlState).where(CompanyCrawlState.company_id == company.id)
            )
            # The cursor columns are named for Workday, the first board that
            # needed them; a company has one board, so any board uses them.
            cursor, pending_cursor = await hydrate(
                fetcher,
                seed.slug,
                pages,
                previous,
                state.workday_detail_cursor if state else None,
                state.workday_pending_cursor if state else None,
                max_age_days=get_settings().posting_max_age_days,
            )
    except Blocked as exc:
        log.info("crawl_blocked", company=seed.name, reason=str(exc))
        result.skipped_reason = str(exc)
        result.blocked = True
        return result
    except Exception as exc:  # noqa: BLE001 - one bad host must not stop the cycle
        log.warning("crawl_fetch_failed", company=seed.name, error=type(exc).__name__)
        result.error = f"fetch failed: {type(exc).__name__}"
        return result

    if before_write is not None:
        await before_write()
    if hydrate is not None:
        if state is None:
            state = CompanyCrawlState(company_id=company.id)
            session.add(state)
        state.workday_detail_cursor = cursor
        state.workday_pending_cursor = pending_cursor
    result.fetched = True
    result.waited_seconds = pages.waited_seconds
    company.last_polled_at = datetime.now(UTC)

    board_hash = content_hash(pages.body)
    if company.board_hash == board_hash:
        log.debug("board_unchanged", company=seed.name)
        result.unchanged = True
        return result

    seen_at = datetime.now(UTC)
    stored = await _store(
        session, company, pages.postings, now=seen_at, partial=pages.partial or pages.truncated
    )
    result.new_postings = len(stored.new)
    result.updated_postings = len(stored.updated)
    result.reopened_postings = len(stored.reopened)
    result.changed_posting_ids = stored.changed

    if pages.truncated:
        # We know we did not see the whole board, so we cannot know what is
        # absent from it. Closing on a truncated read is the bulk-close this
        # repo has already been bitten by, with the excuse that it was
        # technically a successful fetch.
        log.warning("crawl_truncated_board_not_closing", company=seed.name)
        result.suspect_parse = True
        await session.flush()
        return result

    if pages.partial:
        # Only the IT families were read (`workday_it`), and every open IT
        # posting held is still listed. The other families were not looked
        # at, so nothing is concluded about them: nothing closes, and the
        # board's hash is not kept as a whole read's. Not a fault.
        log.info("crawl_partial_read_not_closing", company=seed.name)
        await session.flush()
        return result

    result.closed_postings, result.suspect_parse = await _close_missing(
        session, company, pages.postings, seen_at=seen_at, confirmed_empty=pages.confirmed_empty
    )
    if not result.suspect_parse:
        company.board_hash = board_hash
    await session.flush()
    return result


async def crawl_company(
    session: AsyncSession,
    seed: CompanySeed,
    fetcher: PoliteFetcher,
    *,
    force: bool = False,
    on_result: ResultHook | None = None,
    company: Company | None = None,
    before_write: Callable[[], Awaitable[None]] | None = None,
) -> CompanyResult:
    """Poll one company, and hand the outcome to `on_result` if given.

    The hook is the seam through which crawl *state* is written without this
    module knowing that such a thing exists. `packages.crawler.runs` imports
    `CompanyResult` from here; if the recording were called from here the two
    would import each other, and the rule that survives refactors is the one
    the import graph enforces rather than the one a comment asks for.

    It is handed the `Company` row rather than the seed because the state it
    writes is keyed on that row — and `None` when there is no row, which
    happens when the seed names an ATS we have no extractor for and nothing
    was ever upserted.
    """
    result = await _poll_company(
        session, seed, fetcher, force=force, company=company, before_write=before_write
    )
    if on_result is not None:
        company = await session.scalar(select(Company).where(Company.name == seed.name))
        await on_result(company, result)
    return result


async def _record_company_failure(
    session: AsyncSession,
    seed: CompanySeed,
    result: CompanyResult,
    on_result: ResultHook | None,
    before_commit: Callable[[], Awaitable[None]] | None,
) -> None:
    if on_result is None:
        return
    try:
        company = await session.scalar(select(Company).where(Company.name == seed.name))
        if company is None and extractor_for(seed.ats) is not None:
            # The failed poll may have inserted the company before rolling back.
            company = await upsert_company(session, seed)
        await on_result(company, result)
        if before_commit is not None:
            await before_commit()
        await session.commit()
    except ClaimOwnershipLost:
        await session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 - never lose the failed result
        await session.rollback()
        log.warning("crawl_failure_unrecorded", company=seed.name, error=type(exc).__name__)


async def _crawl_one(
    session: AsyncSession,
    seed: CompanySeed,
    fetcher: PoliteFetcher,
    *,
    force: bool,
    on_result: ResultHook | None,
    before_commit: Callable[[], Awaitable[None]] | None,
) -> CompanyResult:
    try:
        result = await crawl_company(session, seed, fetcher, force=force, on_result=on_result)
        if before_commit is not None:
            await before_commit()
        await session.commit()
        return result
    except ClaimOwnershipLost:
        await session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 - one broken company must not stop the cycle
        await session.rollback()
        log.warning("crawl_company_failed", company=seed.name, error=type(exc).__name__)
        result = CompanyResult(company=seed.name, error=f"crawl failed: {type(exc).__name__}")
        await _record_company_failure(session, seed, result, on_result, before_commit)
        return result


async def crawl_all(
    session: AsyncSession,
    seeds: list[CompanySeed],
    fetcher: PoliteFetcher,
    *,
    force: bool = False,
    on_result: ResultHook | None = None,
    report: CrawlReport | None = None,
    commit_each: bool = False,
    before_commit: Callable[[], Awaitable[None]] | None = None,
) -> CrawlReport:
    """Run a full cycle over the registry.

    Does not commit unless `commit_each=True`, which the worker passes so each
    company's `FOR UPDATE` lock is released as soon as its poll finishes rather
    than held for the whole cycle. In that mode a company that raises is rolled
    back and recorded as failed, and the cycle moves on. By default the caller
    owns the transaction and exceptions propagate. The worker's optional
    `before_commit` hook fences each company transaction against claim loss.

    A caller may pass the `report` in rather than take the returned one. That
    looks redundant until the cycle raises partway: the report built here is
    lost with the stack frame, so a caller recording the run would write zeros
    over a cycle that had in fact polled most of the registry.
    """
    report = report if report is not None else CrawlReport()
    if commit_each and session.in_transaction():
        # Seal caller setup (such as `start_run`) before company 1 so a
        # rollback on the first seed cannot erase it.
        await session.commit()
    for seed in seeds:
        if commit_each:
            result = await _crawl_one(
                session,
                seed,
                fetcher,
                force=force,
                on_result=on_result,
                before_commit=before_commit,
            )
        else:
            result = await crawl_company(session, seed, fetcher, force=force, on_result=on_result)
        report.results.append(result)
    log.info("crawl_cycle_complete", summary=report.summary())
    return report
