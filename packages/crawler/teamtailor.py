"""Read Teamtailor's public /jobs listing."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from packages.crawler.extract import ExtractedPosting, workplace_label
from packages.crawler.html_board import TENANT, Element, HtmlBoardExtractor, host_for, posting

SELECTORS = {
    "list": "#jobs_list_container",
    "row": "li",
    "link": "a",
    "title": "span",
    "labels": ".text-md",
    "workplace": ".inline-flex",
    "empty_container": ".relative",
    "empty_heading": "h3",
    "next": "a",
}


def slug_for(url: str) -> str | None:
    host = host_for(url)
    if not host or not re.fullmatch(rf"(?:{TENANT}\.)+teamtailor\.com", host):
        return None
    if host in {"www.teamtailor.com", "api.teamtailor.com", "app.teamtailor.com"}:
        return None
    return host if urlsplit(url).path.rstrip("/") == "/jobs" else None


def custom_board_from_page(body: str, url: str) -> str | None:
    host = host_for(url)
    if (
        not host
        or slug_for(url)
        or urlsplit(url).path.rstrip("/") != "/jobs"
        or "teamtailor-cdn.com/assets/careersite-" not in body
    ):
        return None
    try:
        TeamtailorExtractor().parse(body, host)
    except ValueError:
        return None
    return host


class TeamtailorExtractor(HtmlBoardExtractor):
    ats = "teamtailor"
    next_selector = SELECTORS["next"]

    def board_url(self, company_slug: str) -> str:
        url = f"https://{company_slug}/jobs"
        if not re.fullmatch(rf"(?:{TENANT}\.)+{TENANT}", company_slug) or not host_for(url):
            raise ValueError("Teamtailor requires a board hostname")
        return url

    def read(self, document: Element, board_url: str) -> list[ExtractedPosting]:
        listing = document.first(SELECTORS["list"])
        if listing is None:
            for container in document.all(SELECTORS["empty_container"]):
                if container.attrs.get("data-blocks--jobs-target") == "jobsContainer" and any(
                    heading.text() == "No open positions right now"
                    for heading in container.all(SELECTORS["empty_heading"])
                ):
                    return []
            raise ValueError("Teamtailor listing is missing")

        rows = listing.all(SELECTORS["row"])
        if not listing.closed or not rows:
            raise ValueError("Teamtailor listing is incomplete")
        items = []
        for row in rows:
            link = row.first(SELECTORS["link"])
            if not row.closed or link is None:
                raise ValueError("Teamtailor job link is missing")
            title = next(
                (
                    node.attrs["title"]
                    for node in link.all(SELECTORS["title"])
                    if "title" in node.attrs
                ),
                "",
            )
            labels = link.first(SELECTORS["labels"])
            workplace = labels.first(SELECTORS["workplace"]) if labels else None
            plain = (
                [node.text() for node in labels.all("span") if not node.attrs and node.text()]
                if labels
                else []
            )
            # Two plain values identify the department followed by the location.
            # A single plain value can be either field.
            location = plain[1] if len(plain) == 2 else None
            mode = workplace.text() if workplace else None
            items.append(
                posting(
                    self.ats,
                    board_url,
                    link.attrs.get("href", ""),
                    r"/jobs/(?P<id>[0-9]+)(?:-[^/]+)?/?",
                    title.strip(),
                    location,
                    mode if workplace_label(mode) else None,
                )
            )
        return items
