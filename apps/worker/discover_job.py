"""Discovery handler — poll the aggregators, then grow the registry.

Runs on its own task kind rather than inside the crawl. The two answer
different questions on different clocks: the crawl re-reads boards the owner
chose and wants to be current, while discovery trawls for companies nobody
listed and is useful daily at most. Folding discovery into the crawl would
tie the slow, broad job to the fast, narrow one's schedule.

Idempotent, like every handler here: postings are keyed by a source-namespaced
external id, and promotion skips companies the registry already carries.
"""

from __future__ import annotations

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.queue import ClaimedTask
from packages.crawler.discover import ingest, promote, verify_open
from packages.crawler.fetch import build_fetcher
from packages.matching.incremental import run_matching_pass

log = structlog.get_logger(__name__)

DISCOVER_TASK_KIND = "discover"


async def handle_discover(session: AsyncSession, claimed: ClaimedTask) -> None:
    """Ingest every aggregator, promote what resolved, score what is new."""
    payload = claimed.task.payload_json or {}

    async with build_fetcher() as fetcher:
        report = await ingest(
            session,
            fetcher,
            limit=int(payload.get("limit", 500)),
            resolve_ats=bool(payload.get("resolve_ats", True)),
        )
    log.info("discovery_report", summary=report.summary())

    if payload.get("promote", True):
        report.promoted = await promote(session, seed_path=payload.get("seed_path"))

    # Aggregator postings have no board to re-read, so nothing else in the
    # system would ever notice they had closed.
    if payload.get("verify", True):
        async with build_fetcher() as fetcher:
            report.verified, report.closed_stale, report.leads_read = await verify_open(
                session, fetcher, limit=int(payload.get("verify_limit", 50))
            )

    if not report.new_postings and not report.leads_read:
        return

    matching = await run_matching_pass(session)
    log.info("discovery_matching", summary=matching.summary())
