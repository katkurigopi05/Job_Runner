"""`make doctor` — check this machine before a run.

Prints one line per check and exits non-zero when something required is
broken, so it is usable as a precondition in a script and not only by eye.
"""

from __future__ import annotations

import asyncio
import sys

from apps.cli.machine import render
from packages.core.doctor import run


def main() -> int:
    report = asyncio.run(run())
    print(render(report))
    return 0 if report.healthy else 1


if __name__ == "__main__":
    sys.exit(main())
