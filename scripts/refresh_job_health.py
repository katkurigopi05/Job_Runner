"""Read the job-health warning of every open match again, after its rules change.

    make refresh-job-health           # count what would change, write nothing
    make refresh-job-health write=1   # store it

Changes the warning only. Scores, reasons and the postings stay as they are.
"""

from __future__ import annotations

import argparse
import asyncio

from packages.core.db import get_sessionmaker
from packages.matching.job_health import refresh


async def run(*, write: bool) -> str:
    async with get_sessionmaker()() as session:
        changes = await refresh(session, write=write)
    lines = [f"{count:>8,}  {change}" for change, count in changes.most_common()]
    lines.append("Stored." if write else "Nothing was written. Add write=1 to store this.")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Refresh the job-health warning.")
    parser.add_argument("--write", action="store_true", help="store the result")
    print(asyncio.run(run(write=parser.parse_args().write)))
