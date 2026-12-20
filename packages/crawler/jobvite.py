"""Read the public Jobvite tenant listing."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from packages.crawler.extract import ExtractedPosting
from packages.crawler.html_board import TENANT, Element, HtmlBoardExtractor, host_for, posting

SELECTORS = {
    "list": ".jv-job-list",
    "row": "tr",
    "heading": ".jv-job-list-name",
    "link": "a",
    "location": ".jv-job-list-location",
    "next": "a",
}
HOST = "jobs.jobvite.com"


def slug_for(url: str) -> str | None:
    if host_for(url) != HOST:
        return None
    match = re.fullmatch(rf"/({TENANT})(?:/jobs)?/?", urlsplit(url).path)
    return match[1] if match else None


class JobviteExtractor(HtmlBoardExtractor):
    ats = "jobvite"
    retired_host = "search.jobvite.com"
    next_selector = SELECTORS["next"]

    def board_url(self, company_slug: str) -> str:
        if not re.fullmatch(TENANT, company_slug):
            raise ValueError("Jobvite requires a tenant slug")
        return f"https://{HOST}/{company_slug}/jobs"

    def read(self, document: Element, board_url: str) -> list[ExtractedPosting]:
        tables = document.all(SELECTORS["list"])
        if not tables or any(not table.closed for table in tables):
            raise ValueError("Jobvite listing is missing or incomplete")

        items = []
        slug = urlsplit(board_url).path.split("/")[1]
        for table in tables:
            for row in table.all(SELECTORS["row"]):
                if row.first("th") and not row.first("td"):
                    continue
                heading = row.first(SELECTORS["heading"])
                link = heading.first(SELECTORS["link"]) if heading else None
                if not row.closed or link is None:
                    raise ValueError("Jobvite job link is missing")
                place = row.first(SELECTORS["location"])
                location = place.text() if place else None
                items.append(
                    posting(
                        self.ats,
                        board_url,
                        link.attrs.get("href", ""),
                        rf"/{re.escape(slug)}/job/(?P<id>[a-zA-Z0-9_-]+)/?",
                        link.text(),
                        location or None,
                        location,
                    )
                )
        if not items:
            raise ValueError("Jobvite listing has no recognizable job rows")
        return items
