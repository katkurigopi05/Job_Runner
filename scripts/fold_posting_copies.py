"""`make fold-copies` — fold the twins stored before the one-row-per-post rule.

    python -m scripts.fold_posting_copies           # dry run: what would fold
    python -m scripts.fold_posting_copies --apply   # fold; run `make backup` first

The owner's rule of 2026-12-07 (`packages/crawler/copies.py`). The crawler folds
a twin when it stores or reads one; this folds the ones already stored. A dry run
makes the same changes in a transaction and rolls it back, so its counts are the
apply's. Prints counts only.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.db import get_sessionmaker
from packages.core.models import Posting
from packages.crawler.copies import PLACE_KEY, TITLE_KEY, fold


@dataclass(frozen=True)
class Summary:
    companies: int
    folded: int
    left_for_owner: int


async def fold_all(session: AsyncSession) -> Summary:
    """Fold every open twin in the database. Does not commit."""
    open_with_text = (
        Posting.closed_at.is_(None),
        Posting.company_id.is_not(None),
        Posting.description_raw.is_not(None),
    )
    groups = (
        await session.execute(
            select(Posting.company_id, TITLE_KEY, PLACE_KEY)
            .where(*open_with_text)
            .group_by(Posting.company_id, TITLE_KEY, PLACE_KEY)
            .having(func.count() > 1)
        )
    ).all()
    if not groups:
        return Summary(0, 0, 0)
    rows = await session.execute(
        select(Posting.company_id, Posting.id).where(
            *open_with_text,
            tuple_(Posting.company_id, TITLE_KEY, PLACE_KEY).in_([tuple(g) for g in groups]),
        )
    )
    by_company: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for company_id, posting_id in rows:
        by_company[company_id].append(posting_id)
    folded = left = 0
    for company_id, posting_ids in by_company.items():
        report = await fold(session, company_id, posting_ids)
        folded += len(report.folded)
        left += report.left_for_owner
    return Summary(companies=len(by_company), folded=folded, left_for_owner=left)


async def _main(apply: bool) -> int:
    async with get_sessionmaker()() as session:
        before = await session.scalar(
            select(func.count()).select_from(Posting).where(Posting.closed_at.is_(None))
        )
        summary = await fold_all(session)
        if apply:
            await session.commit()
        else:
            await session.rollback()
    verb = "Folded" if apply else "Would fold"
    after = (before or 0) - summary.folded
    print(
        f"{verb} {summary.folded} postings into the one they repeat, at "
        f"{summary.companies} companies; open postings {before} -> {after}."
    )
    if summary.left_for_owner:
        print(f"Left {summary.left_for_owner} groups whose twins both hold your records.")
    if not apply:
        print("Dry run: nothing changed. Run `make backup`, then `make fold-copies apply=1`.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="fold (default: dry run)")
    return asyncio.run(_main(parser.parse_args().apply))


if __name__ == "__main__":
    raise SystemExit(main())
