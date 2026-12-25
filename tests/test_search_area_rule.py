"""One rule everywhere: California in any working mode, the rest of the US remote only.

Owner, 2026-12-24: "california anymode and us remote only". Until then a job
whose location said neither was kept as a maybe: 2,186 of 12,173 open IT jobs.
"""

from __future__ import annotations

import pytest

from packages.core.config import Settings
from packages.matching.locality import area_exclusion, prose_can_keep
from packages.matching.search import SearchFilters, matches

KEPT = [
    ("San Jose, CA", ""),
    ("Hybrid - Oakland, CA", ""),
    ("Los Angeles, CA (On-site)", ""),
    ("Austin, TX; San Diego, CA", ""),
    ("2 Locations", ""),
    ("Remote", "Open to anyone in the United States."),
    ("100% Remote", "Benefits include a 401(k)."),
    ("Remote - US", ""),
    ("Austin, TX (Remote)", ""),
    ("Remote (United States); Remote (Canada)", ""),
    ("Remote (North America)", ""),
    ("Remote - Americas", ""),
    ("Remote-NAMER", ""),
    ("Remote - US; Remote - UK; Remote - India", ""),
    ("Home Based - Americas; Home based - EMEA", ""),
    ("Canada; United States", "This role is fully remote."),
    ("Fully Remote", "Our team is in Ohio."),
    ("Remote Position", "Hours are 9 to 5 EST."),
    ("Remote (EST timezone)", ""),
    ("Virtual United States", ""),
    ("United States Work at Home", ""),
    ("Home Office, USA", ""),
    ("United States", "This role is fully remote."),
    ("", "This role is fully remote, anywhere in the US."),
]
LEFT_OUT = [
    # Owner, 2026-12-24: a remote job that never mentions the US is hidden.
    ("Remote", ""),
    ("Remote", "Join a distributed team."),
    ("100% Remote", "ABOUT US: we build tools."),
    ("Remote", "Open to candidates outside the US."),
    ("", "This role is fully remote."),
    ("United States", ""),
    ("US", ""),
    ("", ""),
    ("Hybrid", ""),
    ("Global", ""),
    ("Austin, TX", ""),
    ("Hybrid - Seattle, WA", "Some remote work is possible."),
    ("Addis Ababa, Ethiopia", ""),
    ("Zamudio", ""),
    ("Remote - Poland; New York, NY", ""),
    ("Remote (Canada)", ""),
    ("Remote - Latin America", ""),
    ("North America", ""),
    ("US-Nationwide-FIELD", ""),
    ("Canada; United States", ""),
    ("Remote Canada; US - Houston, TX", ""),
    ("Remote - UK; Remote - India", ""),
    ("Remote - International", ""),
    ("Virtual, Germany", ""),
    ("Home Office, London, UK", ""),
    ("Remote, KSA", ""),
]


def _reason(location: str, body: str = "", **facts):
    return area_exclusion(
        location,
        title="Data Engineer",
        description=body,
        remote_outside_california=True,
        allow_unknown_location=False,
        **facts,
    )


@pytest.mark.parametrize(("location", "body"), KEPT)
def test_california_in_any_mode_and_us_remote_are_kept(location, body):
    assert _reason(location, body) is None


@pytest.mark.parametrize(("location", "body"), LEFT_OUT)
def test_everything_else_is_left_out(location, body):
    assert _reason(location, body) is not None


@pytest.mark.parametrize(
    ("title", "location", "kept"),
    [
        ("Data Scientist | San Diego, CA", "United States", True),
        ("Web Developer | Alpharetta GA, Sunnyvale CA and Frisco TX", "United States", True),
        ("Data Scientist (Austin, TX)", "United States", False),
        ("Data Scientist | San Diego, CA", "Austin, TX", False),
        ("Virtual Reality Engineer", "United States", False),
    ],
)
def test_a_title_places_a_job_whose_location_is_only_the_country(title, location, kept):
    reason = area_exclusion(
        location,
        title=title,
        description="",
        remote_outside_california=True,
        allow_unknown_location=False,
    )
    assert (reason is None) is kept


@pytest.mark.parametrize(
    ("facts", "kept"),
    [
        ({"country_code": "US", "is_remote": True}, True),
        ({"country_code": "US", "state_code": "CA", "is_remote": False}, True),
        ({"country_code": "US", "state_code": "TX", "is_remote": True}, True),
        ({"country_code": "US", "state_code": "TX", "is_remote": False}, False),
        ({"country_code": "US"}, False),
        ({"country_code": "US", "is_remote": False}, False),
        ({"country_code": "CA", "is_remote": True}, False),
    ],
)
def test_the_boards_own_fields_are_read(facts, kept):
    assert (_reason("Main Campus", **facts) is None) is kept


def test_remote_from_anywhere_in_the_world_can_be_done_from_the_us():
    assert _reason("Anywhere in the world", is_remote=True) is None


def test_a_region_that_covers_the_us_counts_among_the_boards_offices():
    offices = (
        ("Home Based - Americas", None, None, True),
        ("Home based - EMEA", None, None, True),
    )
    where = "Home Based - Americas; Home based - EMEA"
    assert _reason(where, is_remote=True, offices=offices) is None


def test_a_board_that_says_not_remote_outranks_the_benefits_blurb():
    body = "This role is fully remote."
    assert _reason("United States", body, country_code="US", is_remote=False) is not None


def test_one_of_several_offices_in_the_area_is_enough():
    offices = (("Pune", "IN", None, None), ("HQ West", "US", "CA", None))
    assert _reason("Pune; HQ West", offices=offices) is None


@pytest.mark.parametrize("location", ["United States", "", "Austin, TX", "Hybrid", "Remote"])
def test_a_reason_the_description_can_undo_says_so(location):
    # The assistant and the counts read a description only for these.
    assert prose_can_keep(_reason(location) or "")


def test_abroad_is_final():
    assert not prose_can_keep(_reason("Berlin, Germany") or "")


def test_the_loose_reading_still_keeps_a_maybe():
    for location in ("United States", "", "Zamudio"):
        assert (
            area_exclusion(location, title=None, description="", remote_outside_california=True)
            is None
        )


def test_the_strict_rule_is_what_ships():
    assert Settings.model_fields["search_unstated_location"].default is False


def test_the_matches_list_follows_it(posting_at):
    strict = SearchFilters(us_only=True, allow_unknown_location=False)
    assert matches(posting_at("San Jose, CA"), strict).kept
    assert not matches(posting_at("United States"), strict).kept


@pytest.fixture
def posting_at():
    from packages.core.models import Posting

    def make(location: str) -> Posting:
        return Posting(title="Data Engineer", location=location, description_raw="")

    return make
