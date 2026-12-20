"""Read JazzHR's public /apply listing."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from packages.crawler.extract import ExtractedPosting
from packages.crawler.html_board import TENANT, Element, HtmlBoardExtractor, host_for, posting

SELECTORS = {
    "list": ".job-board-list",
    "row": ".list-group-item",
    "heading": ".list-group-item-heading",
    "link": "a",
    "location": ".list-group-item-text",
    "location_marker": ".fa-map-marker",
    "empty": "title",
    "next": "a",
}


def slug_for(url: str) -> str | None:
    host = host_for(url)
    if not host or urlsplit(url).path.rstrip("/") != "/apply":
        return None
    match = re.fullmatch(rf"({TENANT})\.applytojob\.com", host)
    return match[1] if match and match[1] not in {"www", "app", "api"} else None


class JazzHRExtractor(HtmlBoardExtractor):
    ats = "jazzhr"
    next_selector = SELECTORS["next"]

    def board_url(self, company_slug: str) -> str:
        url = f"https://{company_slug}.applytojob.com/apply"
        if slug_for(url) != company_slug:
            raise ValueError("JazzHR requires a tenant slug")
        return url

    def read(self, document: Element, board_url: str) -> list[ExtractedPosting]:
        listing = document.first(SELECTORS["list"])
        if listing is None:
            title = document.first(SELECTORS["empty"])
            if title and title.closed and title.text() == "JazzHR - Inactive Career Page":
                return []
            raise ValueError("JazzHR listing is missing")

        rows = listing.all(SELECTORS["row"])
        if not listing.closed or not rows:
            raise ValueError("JazzHR listing is incomplete")
        items = []
        for row in rows:
            heading = row.first(SELECTORS["heading"])
            link = heading.first(SELECTORS["link"]) if heading else None
            if not row.closed or link is None:
                raise ValueError("JazzHR job link is missing")
            labels = row.first(SELECTORS["location"])
            location = (
                next(
                    (
                        node.text()
                        for node in labels.all("li")
                        if node.first(SELECTORS["location_marker"])
                    ),
                    None,
                )
                if labels
                else None
            )
            items.append(
                posting(
                    self.ats,
                    board_url,
                    link.attrs.get("href", ""),
                    r"/apply/(?P<id>[a-zA-Z0-9]+)(?:/[^/]+)?/?",
                    link.text(),
                    location,
                    location,
                )
            )
        return items
