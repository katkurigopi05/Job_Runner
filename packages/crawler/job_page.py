"""One posting's text, read from its own page.

A job page usually carries a schema.org JobPosting. Some public pages carry
none, or an empty block a script fills in later, and still hold the whole text
elsewhere: on 2026-12-22 that was 122 Phenom, 26 Paylocity and 7 Breezy pages
in one run. `otherwise` says where a system keeps it.
"""

from __future__ import annotations

from collections.abc import Callable

from packages.crawler import jsonld
from packages.crawler.extract import ExtractedPosting, parse_timestamp, posting_hash, strip_html


def read_job_page(
    body: str, listing: ExtractedPosting, otherwise: Callable[[str], str | None]
) -> ExtractedPosting | None:
    """`listing` with the page's text, or None when the page has no text for it."""
    description: str | None = None
    posted: object = None
    for node in jsonld.job_postings(body):
        text = node.get("description")
        description = strip_html(text if isinstance(text, str) else None)
        if description:
            posted = node.get("datePosted")
            break
    description = description or otherwise(body)
    if not description:
        return None
    result = listing.model_copy(
        update={
            "description_raw": description,
            "published_at": listing.published_at or parse_timestamp(posted),
        }
    )
    result.content_hash = posting_hash(result)
    return result
