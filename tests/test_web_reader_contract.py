"""What every web-page job-site reader has to do with a recorded board."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from packages.crawler import breezy, jazzhr, jobvite, paylocity, teamtailor
from packages.crawler.extract import ExtractedPosting, PostingExtractor

FIXTURES = Path(__file__).parent / "fixtures"
PAYLOCITY_ID = "0136e448-2ebc-4615-ba54-adf9d180d4fb"


@dataclass(frozen=True)
class WebReader:
    extractor: PostingExtractor
    page: str
    slug: str

    def read(self, page: str | None = None) -> list[ExtractedPosting]:
        return self.extractor.parse(page or self.page, self.slug)


READERS = {
    "breezy": WebReader(
        breezy.BreezyExtractor(), (FIXTURES / "breezy/gozem-list.json").read_text(), "gozem"
    ),
    "paylocity": WebReader(
        paylocity.PaylocityExtractor(),
        (FIXTURES / "paylocity/cpt-board.html").read_text(),
        PAYLOCITY_ID,
    ),
    "jazzhr": WebReader(
        jazzhr.JazzHRExtractor(), (FIXTURES / "jazzhr/sendoso.html").read_text(), "sendoso"
    ),
    "jobvite": WebReader(
        jobvite.JobviteExtractor(), (FIXTURES / "jobvite/egnyte.html").read_text(), "egnyte"
    ),
    "teamtailor": WebReader(
        teamtailor.TeamtailorExtractor(),
        (FIXTURES / "teamtailor/getaccept.html").read_text(),
        "jobs.getaccept.com",
    ),
}


@pytest.fixture(params=READERS.values(), ids=READERS.keys())
def reader(request: pytest.FixtureRequest) -> WebReader:
    return request.param


def test_every_job_has_its_own_id(reader: WebReader) -> None:
    ids = [p.external_id for p in reader.read()]
    assert ids and all(ids) and len(ids) == len(set(ids))


def test_reading_twice_gives_the_same_jobs(reader: WebReader) -> None:
    assert reader.read() == reader.read()


def test_every_job_has_a_title_and_a_link(reader: WebReader) -> None:
    for posting in reader.read():
        assert posting.title and posting.title.strip()
        assert posting.url.startswith("https://")


def test_a_new_title_keeps_the_jobs_ids(reader: WebReader) -> None:
    before = reader.read()
    title = before[0].title
    written = title if title in reader.page else title.replace("&", "&amp;")

    after = reader.read(reader.page.replace(written, "Changed Title"))

    assert after[0].title == "Changed Title"
    assert [p.external_id for p in after] == [p.external_id for p in before]
