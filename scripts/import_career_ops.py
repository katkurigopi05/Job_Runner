"""Read career-ops' employer registry into Jobrunner — `make import-career-ops`.

    make import-career-ops src=~/career-ops              # write the directory, report
    make import-career-ops src=~/career-ops register=1   # and add the new companies

Writes `storage/board_directories/career-ops-registry.csv`, which discovery
reads from then on to propose a board for a company it has not resolved (see
`packages/crawler/career_ops_registry.py`). Offline: the checkout is read from
disk and nothing is fetched.

`register=1` also adds, as `unverified` candidates, the boards whose company
name and board the table do not hold yet. A held name is left alone whatever
its status, so a same-named employer's board never replaces the owner's own
lead. `make crawl dispatch=1` then checks each one before it is polled.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company
from packages.crawler.board_directory import BoardDirectory, directory_root
from packages.crawler.career_ops_registry import (
    POLL_INTERVAL_S,
    READABLE_ATS,
    read_registry,
    write_directory,
)
from packages.crawler.company_csv import Classified, TriageReport, read_rows, triage
from packages.crawler.registry import register_candidates

#: Our names for the systems kept, for the second filter after triage.
_KEPT_ATS = frozenset(READABLE_ATS.values())


def main(argv: list[str] | None = None) -> int:
    """Sync entry point — the one the Makefile and the shell call."""
    return asyncio.run(run(argv))


async def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("src", type=Path, help="a career-ops checkout (v2.0 or later)")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="directory to write into (default: storage/board_directories)",
    )
    parser.add_argument(
        "--register",
        action="store_true",
        help="add the boards whose company the table does not hold yet, as candidates",
    )
    args = parser.parse_args(argv)

    try:
        read = read_registry(args.src)
    except (OSError, ValueError) as exc:
        print(exc)
        return 1
    _print_read(read.by_ats(), read.skipped)
    if not read.boards:
        print("No boards kept; nothing written.")
        return 1

    path = write_directory(read.boards, args.out or directory_root())
    usable = len(BoardDirectory.from_files([path]))
    print(f"\nwrote {len(read.boards):,} boards to {path}")
    print(f"  discovery can propose {usable:,} of them (Greenhouse, Lever, Ashby, Workable)")

    rows, _ = read_rows(path)
    boards = [entry for entry in triage(rows).promotable if entry.ats in _KEPT_ATS]
    print(f"  {len(boards):,} are boards the crawler reads as they are")

    if not args.register:
        print("\nreport only — pass register=1 to add the new ones as candidates")
        return 0
    print()
    print(await _register(boards, source_file=str(path)))
    print("Run `make crawl dispatch=1` to check them; discovery runs when nothing else waits.")
    return 0


def _print_read(by_ats: dict[str, int], skipped: dict[str, int]) -> None:
    print(f"{sum(by_ats.values()):,} boards kept from the career-ops registry")
    for ats, count in sorted(by_ats.items(), key=lambda item: -item[1]):
        print(f"  {ats:<12} {count:>7,}")
    if skipped:
        print(f"{sum(skipped.values()):,} lines not kept:")
        for reason, count in sorted(skipped.items(), key=lambda item: -item[1]):
            print(f"  {count:>7,}  {reason}")


async def _register(boards: Sequence[Classified], *, source_file: str) -> str:
    from packages.core.db import get_sessionmaker

    async with get_sessionmaker()() as session:
        message = await register_new(session, boards, source_file=source_file)
        await session.commit()
    return message


async def register_new(
    session: AsyncSession, boards: Sequence[Classified], *, source_file: str
) -> str:
    """Add the boards the table does not hold, by board and by name. Does not commit."""
    held = await held_boards(session)
    fresh = [entry for entry in boards if board_key(entry) not in held]
    report = TriageReport(total=len(fresh), promotable=fresh)
    outcome = await register_candidates(
        session,
        report,
        source_file=source_file,
        create_only=True,
        poll_interval_s=POLL_INTERVAL_S,
    )
    return (
        f"{len(boards) - len(fresh):,} boards already in the table, left alone; "
        f"registered into the database: {outcome.summary()}"
    )


def board_key(entry: Classified) -> tuple[str, str]:
    return (entry.ats or "", (entry.slug or "").lower())


async def held_boards(session: AsyncSession) -> set[tuple[str, str]]:
    """Every `(ats, slug)` a company row already points at, whatever its status."""
    rows = await session.execute(
        select(Company.ats_type, Company.slug).where(
            Company.ats_type.is_not(None), Company.slug.is_not(None)
        )
    )
    return {(ats, slug.lower()) for ats, slug in rows.all()}


if __name__ == "__main__":
    sys.exit(main())
