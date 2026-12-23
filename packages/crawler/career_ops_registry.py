"""career-ops' employer registry, read as a board directory and a candidate list.

career-ops (https://github.com/career-ops-hq/career-ops) ships a community
registry of employer job boards in `employers/boards/<ats>/*.ndjson`: about
60,000 boards on 2026-12-21, one JSON object per line
(`{"ats", "board", "name", "careers_url", "website"?, "region"?, ...}`). The
data is CC BY 4.0, so its attribution travels with every copy made here.

This module reads a checkout of that repository, keeps the boards on systems
the crawler reads, and writes them as one CSV in `storage/board_directories/`.
The one file serves two readers, and the second is the owner's to run:

- **Discovery**, through `board_directory.py`, which proposes a board for a
  company already in the table and still probes it and checks it is the
  company's own (`confirms`) before trusting it.
- **`make import-career-ops register=1`**, which adds the boards whose company
  name the table does not hold yet as `unverified` candidates. A name the table
  already holds is left alone: a same-named employer's board must not replace
  the owner's own lead (`register_candidates(create_only=True)`).

Offline. Nothing here makes a request; the crawler reads the boards later,
through its own rate limiter and robots.txt.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from packages.crawler import jazzhr, paylocity, workday

#: career-ops' name for each system the crawler reads, and ours. Workday is
#: left out: its boards are blocked by Cloudflare as often as not, and
#: evading that is out of scope (CLAUDE.md §2.5).
READABLE_ATS: dict[str, str] = {
    "greenhouse": "greenhouse",
    "ashby": "ashby",
    "lever": "lever",
    "workable": "workable",
    "oraclecloud": "oracle",
    "rippling": "rippling",
    "breezy": "breezy",
    "paylocity": "paylocity",
    "jazzhr": "jazzhr",
}

_BOARD_SLUG_READERS = {
    "paylocity": paylocity.slug_for,
    "jazzhr": jazzhr.slug_for,
}

#: Regions the owner never searches: the feed is the US and Canada.
EXCLUDED_REGIONS = frozenset({"eu"})

#: How often a board registered from here is polled: six hours, like the
#: curated seeds, not the column's hour. About 6,000 of these boards are on
#: Greenhouse, which is two seconds a board at the shared-host floor (§2.6), so
#: one pass takes over three hours; at an hour the host would never be idle,
#: and a board whose postings are all abroad stores nothing, so the weekly
#: no-IT interval never reaches it.
POLL_INTERVAL_S = 6 * 3600

#: `companies.name` is 300 characters; a longer name is not a company name.
MAX_NAME_LENGTH = 300

#: The CSV written for both readers. `ats`, `board` and `name` are the columns
#: `board_directory` recognises; `name` and `careers_url` are the ones
#: `company_csv.read_rows` reads.
CSV_COLUMNS = ("name", "careers_url", "website", "ats", "board", "region")
CSV_FILENAME = "career-ops-registry.csv"
ATTRIBUTION_FILENAME = "career-ops-registry.ATTRIBUTION.md"
ATTRIBUTION = (
    "# career-ops employer registry\n\n"
    "Employer registry by the career-ops contributors, CC BY 4.0, "
    "https://github.com/career-ops-hq/career-ops "
    "(https://creativecommons.org/licenses/by/4.0/). Each contribution is "
    "credited in employers/CHANGELOG.md there.\n\n"
    "Changed here: only the boards on systems Jobrunner reads, outside the EU, "
    "one row per board, with a scheme added to bare website domains.\n"
)

_CONTROL = re.compile(r"[\u0000-\u001f\u007f-\u009f]")
_BARE_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")


@dataclass(frozen=True)
class RegistryBoard:
    ats: str
    board: str
    name: str
    careers_url: str
    website: str = ""
    region: str = ""


@dataclass
class RegistryRead:
    boards: list[RegistryBoard] = field(default_factory=list)
    #: Why a line was not kept, and how often.
    skipped: Counter[str] = field(default_factory=Counter)

    def by_ats(self) -> Counter[str]:
        return Counter(board.ats for board in self.boards)


def boards_root(checkout: Path) -> Path:
    """`employers/boards` of a career-ops checkout, or a ValueError naming what is missing."""
    root = checkout.expanduser() / "employers" / "boards"
    if not root.is_dir():
        raise ValueError(
            f"{checkout}: no employers/boards directory. Point src= at a career-ops "
            "checkout from 2026-12-16 or later (v2.0)."
        )
    return root


def read_registry(checkout: Path) -> RegistryRead:
    """Every kept board in a checkout, one per `(ats, board)`, in file order."""
    root = boards_root(checkout)
    outcome = RegistryRead()
    seen: set[tuple[str, str]] = set()
    for line in _lines(root):
        board, reason = parse_line(line)
        if board is None:
            outcome.skipped[reason] += 1
            continue
        key = (board.ats, board.board.lower())
        if key in seen:
            outcome.skipped["the same board twice"] += 1
            continue
        seen.add(key)
        outcome.boards.append(board)
    return outcome


def _lines(root: Path) -> Iterator[str]:
    for source_ats in sorted(READABLE_ATS):
        for path in sorted((root / source_ats).glob("*.ndjson")):
            with path.open(encoding="utf-8") as handle:
                yield from (line for line in handle if line.strip())


def parse_line(line: str) -> tuple[RegistryBoard | None, str]:
    """One registry line as a board, or None and the reason it was not kept."""
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return None, "not JSON"
    if not isinstance(record, dict):
        return None, "not a JSON object"
    source_ats = _text(record.get("ats"))
    if source_ats not in READABLE_ATS:
        return None, "a system the crawler does not read"
    region = _text(record.get("region")).lower()
    if region in EXCLUDED_REGIONS:
        return None, "a region outside the search area"
    board = _text(record.get("board"))
    name = _text(record.get("name"))
    careers_url = _text(record.get("careers_url"))
    if not board or not name or len(name) > MAX_NAME_LENGTH:
        return None, "no usable board or name"
    if any(_CONTROL.search(value) for value in (board, name, careers_url)):
        return None, "control characters"
    if not _is_web_url(careers_url):
        return None, "no usable careers URL"
    if slug_reader := _BOARD_SLUG_READERS.get(source_ats):
        slug = slug_reader(careers_url)
        if slug is None:
            return None, "careers URL is not a board on this system"
        if slug != board.lower():
            return None, "board does not match careers URL"
        board = slug
    return (
        RegistryBoard(
            ats=READABLE_ATS[source_ats],
            board=board,
            name=name,
            careers_url=careers_url,
            website=_website(_text(record.get("website"))),
            region=region,
        ),
        "",
    )


def workday_site(board: str, careers_url: str) -> tuple[str, str, str] | None:
    """Convert a career-ops Workday key when the URL names the same site."""
    parsed = workday.parse_site(careers_url)
    if parsed is None:
        return None
    host, _, site = parsed
    board_host, _, board_site = board.rpartition("/")
    source_host = board_host.lower().replace("/", ".") + ".myworkdayjobs.com"
    if board_host.count("/") != 1 or source_host != host or board_site != site:
        return None
    return parsed


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_web_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


def _website(raw: str) -> str:
    """A website as a URL: `0g.ai` → `https://0g.ai`. Anything else is dropped."""
    if _is_web_url(raw) and not _CONTROL.search(raw):
        return raw
    domain = raw.lower().removeprefix("www.")
    return f"https://{domain}" if _BARE_DOMAIN.match(domain) else ""


def write_directory(boards: Iterable[RegistryBoard], directory: Path) -> Path:
    """The CSV and its attribution, side by side. Returns the CSV's path."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / CSV_FILENAME
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_COLUMNS)
        for board in boards:
            writer.writerow(
                (
                    board.name,
                    board.careers_url,
                    board.website,
                    board.ats,
                    board.board,
                    board.region,
                )
            )
    (directory / ATTRIBUTION_FILENAME).write_text(ATTRIBUTION, encoding="utf-8")
    return path


__all__ = [
    "ATTRIBUTION",
    "CSV_COLUMNS",
    "CSV_FILENAME",
    "EXCLUDED_REGIONS",
    "POLL_INTERVAL_S",
    "READABLE_ATS",
    "RegistryBoard",
    "RegistryRead",
    "boards_root",
    "parse_line",
    "read_registry",
    "workday_site",
    "write_directory",
]
