"""What every plain job-site reader has to do with a board's answer."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from packages.crawler.extract import (
    AshbyExtractor,
    GreenhouseExtractor,
    LeverExtractor,
    PostingExtractor,
    WorkableExtractor,
)

COMPANY = "example-co"
URL = "https://jobs.example.test"


@dataclass(frozen=True)
class Reader:
    extractor: PostingExtractor
    #: One made-up job, as this site writes it.
    job: Callable[[str, str], dict[str, Any]]
    wrap: Callable[[list[dict[str, Any]]], Any] = lambda jobs: {"jobs": jobs}

    def read(self, *jobs: tuple[str, str]) -> list[str]:
        """The ids read from a board of `(id, title)` jobs."""
        body = json.dumps(self.wrap([self.job(*job) for job in jobs]))
        return [posting.external_id for posting in self.extractor.parse(body, COMPANY)]


READERS = {
    "greenhouse": Reader(
        GreenhouseExtractor(),
        lambda ref, title: {
            "id": ref,
            "title": title,
            "absolute_url": f"{URL}/{ref}",
            "location": {"name": "Remote"},
            "content": "<p>Python</p>",
        },
    ),
    "lever": Reader(
        LeverExtractor(),
        lambda ref, title: {
            "id": ref,
            "text": title,
            "hostedUrl": f"{URL}/{ref}",
            "categories": {"location": "Remote"},
            "description": "<p>Build services.</p>",
        },
        wrap=lambda jobs: jobs,
    ),
    "ashby": Reader(
        AshbyExtractor(),
        lambda ref, title: {
            "id": ref,
            "title": title,
            "location": "Berlin",
            "jobUrl": f"{URL}/{ref}",
            "descriptionHtml": "<p>Pipelines in Python.</p>",
        },
    ),
    "workable": Reader(
        WorkableExtractor(),
        lambda ref, title: {
            "shortcode": ref,
            "title": title,
            "city": "Amsterdam",
            "country": "Netherlands",
            "url": f"{URL}/j/{ref}",
            "description": "<p>Support customers.</p>",
        },
    ),
}


@pytest.fixture(params=READERS.values(), ids=READERS.keys())
def reader(request: pytest.FixtureRequest) -> Reader:
    return request.param


def test_a_new_title_keeps_the_jobs_id(reader: Reader) -> None:
    before = reader.read(("A1", "Engineer"))

    assert before and before == reader.read(("A1", "Senior Engineer"))


def test_two_jobs_with_one_title_keep_their_own_ids(reader: Reader) -> None:
    assert len(set(reader.read(("A1", "Engineer"), ("B2", "Engineer")))) == 2


def test_an_empty_board_has_no_jobs(reader: Reader) -> None:
    assert reader.read() == []
