"""The search area, measured against location strings boards actually wrote.

Every string here is from the owner's 5,948 open postings on 2026-10-02. They
were run through the two rules then live, the scoring gate and the feed, and
three kinds of fault came out:

- **The rules disagreed** on 107 postings: the gate kept a place it did not
  recognize, and the feed dropped it. Thirteen were "SF Office".
- **A list was read as one place**, so "San Francisco, CA; Pittsburgh, PA;
  Toronto, ON" was dropped as foreign because Ontario was in it.
- **Gaps in the vocabularies**: accents ("Zürich"), "U.S." with a full stop,
  a state code without a comma ("Remote - OR"), and a foreign city beside its
  own country's code where that code is also a state's ("Toronto, CA",
  "Berlin, DE").

After: one rule (`locality.area_exclusion`), each listed office judged on its
own, 95 more postings kept, 3 foreign ones dropped, and 0 disagreements.
"""

from __future__ import annotations

import pytest

from packages.core.models import Posting, Profile
from packages.matching.filters import location_matches
from packages.matching.locality import Locality, area_exclusion, locality_of, locations_in
from packages.matching.search import SearchFilters, matches

KEEP = [
    # Lists with an office in the area.
    "San Francisco, CA; Pittsburgh, PA; Toronto, ON; Dallas, TX",
    "Remote US & Canada; Dallas, TX; Phoenix, AZ; Pittsburgh, PA; San Francisco, CA; Toronto, ON",
    "Remote, Canada; Remote, United States",
    "London; Sunnyvale",
    "New York Office; Remotely in the USA",
    "SF, SEA, NYC, CHI",
    # A remote option beside American offices is remote within the country.
    "Houston, TX or Remote",
    # How boards write San Francisco and the United States.
    "SF Office",
    "SF",
    "Remote-United-States",
    "U.S. Remote",
    "Remote - U.S",
    "USCA",
    # A state code with no comma before it.
    "Remote - OR",
    "Remote - DC",
    "Portland, OR - Remote",
    # A Californian city that is also somewhere else.
    "Ontario, CA",
    # No place, or a region that includes the United States.
    "N/A",
    "Remote, Global",
    "Remote (North America)",
    "Remote",
]

DROP = [
    # A foreign city beside its own country's code, which is also a state's.
    "Toronto, CA",
    "CA-Toronto",
    "Berlin, DE",
    "Tel Aviv, IL",
    "Bangalore, IN",
    "Buenos Aires, AR",
    # Accents, and cities the list did not have.
    "Zürich, CH",
    "Malmö",
    "Frankfurt",
    "CDMX3",
    "CRI - Remote",
    "APJ",
    # Provinces.
    "Ontario - Remote",
    "British Columbia; Ontario",
    # A remote option beside only foreign offices gains nothing.
    "Toronto or Remote",
    # On-site in another state, written several ways.
    "Toronto, ON; Dallas, TX; Pittsburgh, PA",
    "UT - Cottonwood Heights",
    "St. Louis",
    "CHI Office",
    "New York, NY; London; Stockholm",
]


def _excluded(location: str) -> str | None:
    return area_exclusion(
        location, title="Software Engineer", description="", remote_outside_california=True
    )


@pytest.mark.parametrize("location", KEEP)
def test_in_the_area(location: str) -> None:
    assert _excluded(location) is None


@pytest.mark.parametrize("location", DROP)
def test_outside_the_area(location: str) -> None:
    assert _excluded(location) is not None


@pytest.mark.parametrize(
    "location",
    [
        "IL, United States",
        "Wilmington NC USA",
        "Devens - MA - US",
        "Clackamas OR US",
        "Richmond, Virginia, United States of America",
        "Glendale, Arizona, United States",
        "California, Maryland, United States",
        "Melville, Suffolk, United States",
        "Melville, Suffolk County, United States",
        "Anytown, Middlesex County, US",
        "Alpharetta, Georgia, United States, Scottsdale, Arizona, United States, United States",
    ],
)
def test_us_state_or_county_places_an_office_outside_california(location: str) -> None:
    assert _excluded(location) == f"location {location!r} is on-site outside California"


@pytest.mark.parametrize(
    "location",
    [
        "Remote, US",
        "United States",
        "San Francisco, CA, US; Remote, US",
        "CA or Remote",
        "San Francisco, California, US; Richmond, Virginia, US",
        "South San Francisco, California, United States, Princeton, New Jersey, United States",
        "California, United States, Oregon, United States, Hawaii, United States",
        "Richmond, Virginia, US or Remote",
        "Remote - Richmond, Virginia, US",
        "Wilmington nc USA",
        "Anytown, Unknown, US",
        "Anytown, Los Angeles County, US",
        "Anytown, Yolo County, US",
        "Anytown, Mariposa County, US",
        "San Francisco, Suffolk, US",
        "San Francisco Office, Suffolk, US",
        "Fairfield, Suffolk County, US",
    ],
)
def test_us_country_suffix_preserves_reachable_and_unknown_locations(location: str) -> None:
    assert _excluded(location) is None


@pytest.mark.parametrize("location", KEEP + DROP)
def test_the_gate_the_feed_and_the_rule_agree(location: str) -> None:
    """They disagreed on 107 postings while each kept its own copy."""
    posting = Posting(title="Software Engineer", location=location, description_raw="")
    profile = Profile(location="San Francisco, CA, USA")
    feed = matches(posting, SearchFilters(us_only=True)).kept

    assert location_matches(profile, posting) == feed == (_excluded(location) is None)


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("SF Office", Locality.BAY_AREA),
        ("U.S. Remote", Locality.UNITED_STATES),
        ("Remote - OR", Locality.UNITED_STATES),
        ("Wichita Metro Area", Locality.UNITED_STATES),
        ("Toronto, CA", Locality.ELSEWHERE),
        ("Berlin, DE", Locality.ELSEWHERE),
        ("Zürich", Locality.ELSEWHERE),
        ("N/A", Locality.UNKNOWN),
        ("LOCATION", Locality.UNKNOWN),
        # Must not move: real American places that share a name or a code.
        ("Dublin, CA", Locality.CALIFORNIA),
        ("Paris, TX", Locality.UNITED_STATES),
        ("Vancouver, WA", Locality.UNITED_STATES),
        ("Portland, OR", Locality.UNITED_STATES),
        ("Indiana", Locality.UNITED_STATES),
    ],
)
def test_the_misreads_are_read(location: str, expected: Locality) -> None:
    assert locality_of(location) is expected


def test_a_list_is_split_on_its_separators_and_not_on_oregon() -> None:
    assert locations_in("Toronto or New York City") == ["Toronto", "New York City"]
    assert locations_in("London; Sunnyvale") == ["London", "Sunnyvale"]
    assert locations_in("Portland, OR - Remote") == ["Portland, OR - Remote"]
    assert locations_in("San Jose, CA") == ["San Jose, CA"]


def test_strict_drops_what_it_cannot_place() -> None:
    """`allow_unknown_location=False` is the owner's rule of 2026-12-24.

    California in any mode, else remote in the United States, and a posting
    has to say so. A place no rule reads does not, and "Remote" alone needs
    the US named somewhere in the posting.
    """

    def strict(location: str) -> str | None:
        return area_exclusion(
            location,
            title=None,
            description=None,
            remote_outside_california=True,
            allow_unknown_location=False,
        )

    assert (strict("Zamudio") or "").endswith("does not say remote")
    assert (strict("Remote") or "").endswith("names the US")
    assert strict("Remote - US") is None
    assert strict("San Francisco, CA") is None


#: Verbatim from the owner's open postings on 2026-10-06. The location field
#: names no place, the title does, and all of them were kept: 50 distinct
#: titles. The first was one of five answers to the owner's own Kafka question.
PLACE_IN_THE_TITLE = [
    ("On-Call Maintenance Specialist, Data Science - Contract Role (India)", "Remote"),
    ("Influencer Marketing Coordinator (Canada)", "Remote"),
    ("Partner Engineer, Spain", "Distributed"),
    ("Senior Customer Engineer, Named - Vancouver, BC ", "Hybrid"),
    ("Principal Partner Engineer, Japan (Based in Tokyo)", "Hybrid"),
    ("Sales Enablement Specialist - EMEA", "Hybrid"),
    ("Senior Account Executive, Turkey - Startups", "Hybrid"),
    ("Director, Strategic Accounts - Toronto", None),
]

#: And what must not move. A title with no place, an American one, and a
#: place abroad in the title of a posting whose location says where it is.
TITLE_DOES_NOT_DECIDE = [
    ("Software Engineer", "Remote"),
    ("Account Executive, Georgia", "Remote"),
    ("Senior Customer Engineer - Seattle", "Hybrid"),
    ("Account Executive, EMEA accounts", "San Francisco, CA"),
    ("Solutions Engineer, Japan Market", "Remote - US"),
]


@pytest.mark.parametrize(("title", "location"), PLACE_IN_THE_TITLE)
def test_a_place_abroad_named_only_in_the_title_is_read(title: str, location: str | None) -> None:
    """Some boards write "Hybrid" in the location field and the place in the title.

    A field that names no place is no evidence, and the rule keeps it. The
    title is the only place left that says where the job is.
    """
    reason = area_exclusion(location, title=title, description="", remote_outside_california=True)

    assert reason is not None and "title" in reason


@pytest.mark.parametrize(("title", "location"), TITLE_DOES_NOT_DECIDE)
def test_the_title_is_read_only_when_the_location_says_nothing(title: str, location: str) -> None:
    assert (
        area_exclusion(location, title=title, description="", remote_outside_california=True)
        is None
    )


# Literal labels printed by the 2026-11-18 audit, plus the owner's Regina case.
AUDIT_FOREIGN = [
    "Chihuahua",
    "DLF CYBERCITY 12B",
    "Cork",
    "Ranjangaon",
    "Baja",
    "Guangzhou Juncheng",
    "Gratkorn",
    "Sysco Regina",
]


@pytest.mark.parametrize("location", AUDIT_FOREIGN)
def test_audited_foreign_labels_are_excluded_even_when_remote(location):
    from packages.matching.locality import wholly_abroad

    assert locality_of(location) is Locality.ELSEWHERE
    assert wholly_abroad(location)
    assert (
        area_exclusion(
            location,
            title="Remote Software Engineer",
            description="This is a remote role.",
            remote_outside_california=True,
        )
        is not None
    )


@pytest.mark.parametrize("location", AUDIT_FOREIGN)
def test_audited_foreign_labels_keep_a_california_office(location):
    assert _excluded(f"{location}; San Francisco, CA") is None


@pytest.mark.parametrize("location", ["Regina, NM", "Cork, KY", "Paris, TX", "Vancouver, WA"])
def test_an_explicit_us_state_overrides_a_foreign_city_name(location):
    assert locality_of(location) is Locality.UNITED_STATES
    assert _excluded(f"Remote - {location}") is None


@pytest.mark.parametrize(
    "location", ["2 Locations", "Sysco Corporate", "In-Office", "Unknown Office"]
)
def test_audit_does_not_turn_an_unreadable_label_into_foreign_evidence(location):
    from packages.matching.locality import wholly_abroad

    assert not wholly_abroad(location)
    assert _excluded(location) is None
