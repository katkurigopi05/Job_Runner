"""The owner's area read strictly: any California office, else remote in the United States.

What gets Qwen vectors (owner, 2026-11-05): "california but remote or hybrid
which we can accept but out of california we need remote". The search area
keeps a location it cannot read; this does not, because the vectors are the
expensive part. Except Workday's "2 Locations": the owner, the same day, "if
job show multiple location they will accept any location".
"""

from __future__ import annotations

import pytest

from packages.matching.locality import california_or_us_remote, names_california_office

REMOTE_BODY = "This role is fully remote."


@pytest.mark.parametrize(
    ("title", "location", "body"),
    [
        ("Data Engineer", "San Francisco, CA", ""),
        ("Data Engineer", "Hybrid - Oakland, CA", ""),
        ("Data Engineer", "Los Angeles, CA (Remote)", ""),
        ("Data Engineer", "Austin, TX; San Jose, CA", ""),
        ("Data Engineer (San Francisco)", "Hybrid", ""),
        ("Data Engineer", "Remote", "Anywhere in the US."),
        ("Data Engineer", "Remote - US", ""),
        ("Data Engineer", "United States (Remote)", ""),
        ("Data Engineer", "Austin, TX (Remote)", ""),
        ("Data Engineer", "Houston, TX or Remote", ""),
        ("Data Engineer", "Denver, CO", REMOTE_BODY),
        ("Data Engineer", None, REMOTE_BODY + " Anywhere in the US."),
        ("Data Engineer", "2 Locations", ""),
        ("Data Engineer", "12 Locations", REMOTE_BODY),
    ],
)
def test_california_in_any_mode_and_us_remote_are_in(title, location, body):
    assert california_or_us_remote(title=title, location=location, description=body)


@pytest.mark.parametrize(
    ("title", "location", "body"),
    [
        ("Data Engineer", "Austin, TX", ""),
        ("Data Engineer", "Hybrid - Seattle, WA", ""),
        ("Data Engineer", "United States", ""),
        ("Data Engineer", None, ""),
        ("Data Engineer", "Remote", ""),
        ("Data Engineer", None, REMOTE_BODY),
        ("Data Engineer", "PH, Taguig", ""),
        ("Data Engineer", "Toronto, ON", ""),
        ("Data Engineer", "Remote - EMEA", ""),
        ("Data Engineer", "CA | BC | Burnaby", ""),
        ("Data Engineer (San Francisco)", "Austin, TX", ""),
    ],
)
def test_out_of_state_on_site_abroad_and_unreadable_are_out(title, location, body):
    assert not california_or_us_remote(title=title, location=location, description=body)


@pytest.mark.parametrize(
    "location",
    [
        "Remote (United States); Remote (Canada)",
        "Remote (United States | Canada)",
        "Remote (US or Canada)",
        "Remote in the United States or Canada",
        "Remote Canada | Remote United States",
        "Remote- US; Remote (Canada)",
        "Gdansk, Poland; Remote - United States; United Kingdom",
        "Remote (New York, New York, United States); Remote (London, United Kingdom)",
        "100% Remote; Washington, DC",
    ],
)
def test_us_remote_beside_another_country_is_in(location):
    assert california_or_us_remote(title="Data Engineer", location=location, description="")


@pytest.mark.parametrize(
    "location",
    [
        "Remote - Poland; New York, NY",
        "New York, NY; Remote (Canada)",
        "New York, NY; Toronto, ON",
        "Toronto, ON or Remote",
        "Remote (United Kingdom); Remote (Canada)",
    ],
)
def test_remote_in_the_other_country_only_is_out(location):
    assert not california_or_us_remote(title="Data Engineer", location=location, description="")


def test_a_body_that_says_remote_counts_for_a_us_and_canada_job():
    where = "United States; Canada"
    assert california_or_us_remote(title="Engineer", location=where, description=REMOTE_BODY)
    assert not california_or_us_remote(title="Engineer", location=where, description="")


@pytest.mark.parametrize(
    ("location", "flag", "kept"),
    [
        ("United States", True, True),
        ("Washington, DC, United States", True, True),
        ("United States; Canada", True, True),
        ("United States", False, False),
        ("United States", None, False),
        ("Hybrid - Austin, TX", True, False),
        ("Toronto, ON", True, False),
        ("Rwanda", True, False),
        # The words beside the job outrank a flag that says no.
        ("Remote - US", False, True),
    ],
)
def test_the_employers_own_remote_field_is_read(location, flag, kept):
    read = california_or_us_remote(
        title="Data Engineer", location=location, description="", is_remote=flag
    )
    assert read is kept


def test_a_canadian_address_is_not_a_california_office():
    assert names_california_office("San Diego, CA", title=None)
    assert not names_california_office("CA | BC | Burnaby", title=None)
    assert not names_california_office("Toronto, ON, CA", title=None)
