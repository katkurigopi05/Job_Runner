"""A board page that was just read, kept for the crawl it is about to start.

Discovery reads a board to confirm whose it is, then queues that board's first
crawl, which asked the host for the same page again. On a shared ATS API every
request is a turn in one line, so each new board cost two turns.

Kept in this process, briefly, and used once. A miss is an ordinary fetch, so a
crawl another process claims, or one that starts after a restart, is unchanged.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import replace
from typing import NamedTuple

from packages.crawler.fetch import FetchResult

#: The crawl is claimed before any more discovery (§24), so within seconds.
#: Past this the page is too old to call the board's current state.
HOLD_S = 300.0

#: All kept pages together. A large board is a few million characters, and a
#: page no crawl comes for would otherwise stay until it goes stale.
MAX_KEPT_CHARS = 50_000_000


class _Kept(NamedTuple):
    page: FetchResult
    at: float


_kept: OrderedDict[str, _Kept] = OrderedDict()
_clock = time.monotonic


def keep(url: str, page: FetchResult) -> None:
    """Hold `page` for `url`'s next crawl, dropping the oldest pages past the bound."""
    _kept.pop(url, None)
    if len(page.text) > MAX_KEPT_CHARS:
        return
    # Its wait and network time were counted when it was fetched.
    _kept[url] = _Kept(replace(page, waited=0.0, network=0.0), _clock())
    while sum(len(held.page.text) for held in _kept.values()) > MAX_KEPT_CHARS:
        _kept.popitem(last=False)


def holds(url: str) -> bool:
    """Whether `url`'s page is here and still fresh."""
    held = _kept.get(url)
    return held is not None and _clock() - held.at <= HOLD_S


def take(url: str) -> FetchResult | None:
    """`url`'s page if it is fresh. It is gone afterwards either way."""
    fresh = holds(url)
    held = _kept.pop(url, None)
    return held.page if held is not None and fresh else None


def clear() -> None:
    _kept.clear()
