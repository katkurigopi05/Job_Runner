"""A job whose place is only "Remote" is shown when it names the United States."""

from __future__ import annotations

import pytest

from packages.matching.locality import (
    area_exclusion,
    california_or_us_remote,
    may_be_in_area,
    remote_without_a_place,
)
from packages.matching.us_mentions import names_us


@pytest.mark.parametrize(
    "text",
    [
        "Based in the US or Canada",
        "Anywhere in the U.S., with travel",
        "UNITED STATES",
        "Operating across North America",
        "Account Executive - Chicago, IL",
        "Wind Hub Technician (Lubbock, TX Area)",
        "Headquartered in New York City",
        "8am-5pm PST",
        "11:30 PM (Eastern Time)",
        "a 401k match",
        "We are an E-Verify employer",
        "US GAAP",
        "Almost 20% of Americans live in a rural community",
        "America’s next-generation power company",
        "across North American and European time zones",
        "HELP US BUILD. Based in the US.",
    ],
)
def test_the_us_is_named(text):
    assert names_us(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "ABOUT US",
        "HELP US BUILD WHAT IS NEXT",
        "Join us and tell us why",
        "rehab therapy (PT, OT, SLP)",
        "ET or CET",
        "A$90,000 to US$",
        "Berlin, DE",
        "based in Latin America or Eastern Europe",
        "a leading Latin American retailer",
        "Tel Aviv, IL",
        "Open to candidates outside of the United States",
        "Work from anywhere in Europe",
    ],
)
def test_the_us_is_not_named(text):
    assert not names_us(text)


def _reason(location, body="", title="Data Engineer", **facts):
    return area_exclusion(
        location,
        title=title,
        description=body,
        remote_outside_california=True,
        allow_unknown_location=False,
        **facts,
    )


def test_the_title_or_the_boards_country_can_name_it():
    assert _reason("Remote", title="Data Engineer - US") is None
    assert _reason("Remote", country_code="US") is None
    assert _reason("Remote", offices=(("Home", "US", None, True),)) is None
    assert _reason("Remote", title="Data Engineer") is not None


def test_a_board_that_says_not_remote_does_not_hide_the_us_in_the_text():
    # Only the location can overrule the flag, and "Remote" does.
    assert _reason("Remote", "Anywhere in the US.", is_remote=False) is None


def test_naming_the_us_does_not_admit_a_job_placed_abroad_or_on_site():
    body = "A US company with a 401(k)."
    for location in ("Remote - Poland", "Berlin, Germany", "Austin, TX", "Hybrid"):
        assert _reason(location, body) is not None


def test_a_bare_remote_job_page_is_still_read():
    """Left unread, it could never show that it names the US."""
    assert not california_or_us_remote(title="Data Engineer", location="Remote", description=None)
    for location in ("Remote", "100% Remote", "San Jose, CA", "Remote - US"):
        assert may_be_in_area("Data Engineer", location)
    for location in ("Berlin, Germany", "Austin, TX", "Remote - Poland"):
        assert not may_be_in_area("Data Engineer", location)


def test_remote_without_a_place():
    assert remote_without_a_place(None, "Remote")
    assert remote_without_a_place(None, "", True)
    assert not remote_without_a_place(None, "Remote - US")
    assert not remote_without_a_place(None, "")
    assert not remote_without_a_place(None, "Hybrid", True)
