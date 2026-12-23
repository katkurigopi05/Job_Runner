"""Shared mechanics for public HTML board listings."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

from packages.core.careers import public_url_host
from packages.crawler.details import BoardPages
from packages.crawler.extract import (
    ExtractedPosting,
    _TextExtractor,
    employment_label,
    posting_hash,
    workplace_label,
)
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.public_transport import PublicTransport

TENANT = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    ]
)
_HIDDEN = _TextExtractor.SKIP
_BLOCK = _TextExtractor.BLOCK
_MAX_PAGES = 20


def host_for(url: str) -> str | None:
    try:
        return public_url_host(url) if urlsplit(url).port is None else None
    except ValueError:
        return None


@dataclass
class Element:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Element | str] = field(default_factory=list)
    closed: bool = False

    def all(self, selector: str) -> list[Element]:
        matches: list[Element] = []
        for child in self.children:
            if isinstance(child, str) or child.tag in _HIDDEN:
                continue
            if selector.startswith("."):
                match = selector[1:] in child.attrs.get("class", "").split()
            elif selector.startswith("#"):
                match = selector[1:] == child.attrs.get("id")
            else:
                match = selector == child.tag
            if match:
                matches.append(child)
            matches.extend(child.all(selector))
        return matches

    def first(self, selector: str) -> Element | None:
        return next(iter(self.all(selector)), None)

    def _text(self) -> str:
        return "".join(
            child if isinstance(child, str) else child._text()
            for child in self.children
            if isinstance(child, str) or child.tag not in _HIDDEN
        )

    def text(self) -> str:
        return " ".join(self._text().split())

    def lines(self, without: frozenset[str] = frozenset()) -> str:
        """The visible text, a line per block, leaving out elements of these classes."""
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag not in _HIDDEN and without.isdisjoint(
                child.attrs.get("class", "").split()
            ):
                edge = "\n" if child.tag in _BLOCK else ""
                parts.append(f"{edge}{child.lines(without)}{edge}")
        return "".join(parts)


class _Document(HTMLParser):
    def __init__(self, body: str) -> None:
        super().__init__()
        self.root = Element("")
        self.stack = [self.root]
        self.feed(body)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Element(tag, {name: value or "" for name, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack[index].closed = True
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def section_text(body: str, selector: str, *, without: frozenset[str] = frozenset()) -> str | None:
    """The text of the page's first element matching `selector`, or None."""
    section = _Document(body).root.first(selector)
    if section is None:
        return None
    lines = (" ".join(line.split()) for line in section.lines(without).splitlines())
    return "\n".join(line for line in lines if line) or None


def posting(
    ats: str,
    board_url: str,
    href: str,
    path_pattern: str,
    title: str,
    location: str | None = None,
    workplace: str | None = None,
    employment: str | None = None,
) -> ExtractedPosting:
    url = urlsplit(urljoin(board_url, href))
    match = re.fullmatch(path_pattern, url.path)
    if host_for(url.geturl()) != host_for(board_url) or not match or not title:
        raise ValueError(f"{ats}: invalid job row")
    item = ExtractedPosting(
        external_id=match["id"],
        url=urlunsplit(("https", url.hostname or "", url.path, "", "")),
        title=title,
        location=location,
        listed_location=location,
        ats_type=ats,
        work_arrangement=workplace_label(workplace),
        employment_type=employment_label(employment),
    )
    item.content_hash = posting_hash(item)
    return item


class HtmlBoardExtractor:
    ats: str
    next_selector: str
    retired_host: str | None = None

    def board_url(self, company_slug: str) -> str:
        raise NotImplementedError

    def read(self, document: Element, board_url: str) -> list[ExtractedPosting]:
        raise NotImplementedError

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        return self.read(_Document(body).root, self.board_url(company_slug))

    async def collect(self, fetcher: PoliteFetcher, company_slug: str) -> BoardPages:
        board_url = self.board_url(company_slug)
        if fetcher.transport is not None:
            return await self._collect(fetcher, board_url)
        # Use the same limiter and budgets while pinning requests (including
        # robots.txt) to a public address. Mock transports are injected offline.
        async with replace(
            fetcher, transport=PublicTransport(), robots=None, check_redirect_paths=True
        ) as public_fetcher:
            return await self._collect(public_fetcher, board_url)

    async def _collect(self, fetcher: PoliteFetcher, board_url: str) -> BoardPages:
        board = urlsplit(board_url)

        def same_board(target: str) -> bool:
            if host_for(target) != board.hostname:
                return False
            url = urlsplit(target)
            query = parse_qs(url.query, keep_blank_values=True)
            return (
                url.scheme == "https"
                and url.path.rstrip("/") == board.path
                and not url.fragment
                and (
                    not query
                    or (
                        query.keys() == {"page"}
                        and len(query["page"]) == 1
                        and query["page"][0].isascii()
                        and query["page"][0].isdigit()
                    )
                )
            )

        pages = BoardPages()
        jobs: dict[str, ExtractedPosting] = {}
        visited: set[str] = set()
        url = board_url
        while True:
            if url in visited or len(visited) == _MAX_PAGES or not same_board(url):
                raise ValueError(f"{self.ats}: invalid board pagination")
            visited.add(url)
            response = await fetcher.fetch(url, redirect_allowed=same_board)
            if not response.ok:
                if (
                    self.retired_host
                    and urlsplit(response.final_url or url).hostname == self.retired_host
                ):
                    raise ValueError(f"{self.ats}: retired board")
                raise ValueError(f"{self.ats}: board returned HTTP {response.status}")
            final = response.final_url or url
            document = _Document(response.text).root
            rows = self.read(document, board_url)
            if not rows and jobs:
                raise ValueError(f"{self.ats}: empty continuation")
            for item in rows:
                held = jobs.setdefault(item.external_id, item)
                if held != item:
                    raise ValueError(f"{self.ats}: conflicting rows for {item.external_id}")
            pages.bodies.append(response.text)
            pages.waited_seconds += response.waited
            links = {
                node.attrs.get("href", "")
                for node in document.all(self.next_selector)
                if "next" in node.attrs.get("rel", "").lower().split()
            }
            if not links:
                pages.postings.extend(jobs.values())
                pages.confirmed_empty = not jobs
                return pages
            if len(links) != 1 or "" in links or not rows:
                raise ValueError(f"{self.ats}: invalid next link")
            url = urljoin(final, links.pop())
