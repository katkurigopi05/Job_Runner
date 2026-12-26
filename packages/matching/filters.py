"""Hard filters — the checks that disqualify a posting outright.

Separate from scoring on purpose. A posting that requires a security clearance
the owner does not have is not "a weak match"; it is not a match. Blending
that into a similarity score would let a high keyword overlap paper over a
disqualifier.

Every filter states *why* it excluded something, so a surprising empty feed
can be explained rather than just stared at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from packages.core.config import get_settings
from packages.core.enums import CitizenshipStatus
from packages.core.models import Posting, Profile
from packages.matching.eligibility import (
    Citizenship,
    Evidence,
    PostingEligibility,
    Sponsorship,
    read_posting,
)
from packages.matching.experience import PostingExperience
from packages.matching.experience import read_posting as read_experience
from packages.matching.locality import (
    area_exclusion,
    is_domestic,
    locality_of,
    reads_as_remote,
)
from packages.matching.location_fields import office_facts

#: Seniority ladder, lowest first. Used to reject a mismatch in either
#: direction — an intern posting and a principal posting are both wrong for a
#: mid-level candidate, for opposite reasons.
SENIORITY_LEVELS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "intern",
        ("intern", "internship", "co-op", "coop", "apprentice", "apprenticeship", "trainee"),
    ),
    ("junior", ("junior", "entry level", "entry-level", "graduate", "new grad", "associate")),
    ("mid", ("mid-level", "mid level", "software engineer ii", "engineer ii")),
    ("senior", ("senior", "sr.", "sr ", "lead", "staff")),
    ("principal", ("principal", "distinguished", "architect", "director", "vp", "head of")),
)

_CLEARANCE_RE = re.compile(r"security clearance|ts/sci|top secret|public trust clearance", re.I)


@dataclass
class FilterResult:
    passed: bool
    #: Why it was excluded — one reason per failing filter.
    reasons: list[str] = field(default_factory=list)
    #: What the posting stated about authorization, for a caller that needs it
    #: too: reading it again costs a pass over the whole description.
    eligibility: PostingEligibility | None = None

    def __bool__(self) -> bool:
        return self.passed


#: Markers compiled with word boundaries. Plain substring matching read
#: "Internal Tools Engineer" as an internship and "Cooperative Bank Analyst"
#: as one too, because "intern" and "coop" sit inside both. A miscategorised
#: level then feeds `seniority_ok`, which quietly drops the posting for an
#: applicant it actually suited.
#:
#: Trailing punctuation is stripped before the boundary is applied so "sr."
#: still matches "Sr. Engineer" — `\b` after a full stop matches nothing.
_SENIORITY_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        level,
        re.compile(
            r"\b(?:"
            + "|".join(re.escape(marker.strip().rstrip(".")) for marker in markers)
            + r")\b",
            re.I,
        ),
    )
    for level, markers in SENIORITY_LEVELS
)


def detect_seniority(text: str) -> str | None:
    """The seniority a posting advertises, or None if it does not say."""
    # Highest match wins: "Senior Staff Engineer" is staff-senior, not mid.
    found: str | None = None
    for level, pattern in _SENIORITY_RES:
        if pattern.search(text):
            found = level
    return found


def is_remote(posting: Posting) -> bool:
    """Whether this posting offers remote work. See `locality.reads_as_remote`.

    One definition, because there were two: this read only the title and
    location while `search.matches` also read the body, so the same posting
    could be remote in the feed and on-site to the filter that decides whether
    it is scored at all.
    """
    if posting.is_remote is not None:
        return posting.is_remote
    return reads_as_remote(
        title=posting.title, location=posting.location, description=posting.description_raw
    )


def location_matches(
    profile: Profile,
    posting: Posting,
    *,
    remote_outside_california: bool | None = None,
) -> bool:
    """Whether the owner could hold this role's location.

    Two questions, in order: is it abroad, and — if not — is it somewhere the
    owner would go in person.

    ## Country

    This stopped being a substring test. It split the profile's location on
    commas and asked whether any part appeared anywhere in the posting's. On a
    profile reading `san fransico , ca,usa` that produced exactly the wrong
    answer in both directions:

        'Canada'                 -> kept, because 'ca' is inside 'canada'
        'Costa Rica'             -> kept, because 'ca' is inside 'costa'
        'Vancouver, Canada'      -> kept
        'United States - Remote' -> rejected

    Every Canadian and Costa Rican role passed as California while American
    ones did not. It was the top of the owner's match feed after a real crawl:
    four Elastic roles in Canada and a finance manager in Costa Rica.

    Country is read *before* remoteness. "Remote" is not a place, and on a
    foreign posting it does not mean remote-from-anywhere — it means remote
    within that country. `Spain (Remote)`, `United Kingdom (Remote)` and
    `Republic of Ireland (Remote)` were the three highest-scoring matches in
    the owner's feed once the substring bug was fixed, all kept by an
    `is_remote` short-circuit that ran first. `Remote - US or Canada` is
    unaffected: `locality_of` yields a foreign country name to an explicit US
    signal, so it classifies as UNITED_STATES.

    ## Region

    The owner's search area is one sentence — **California on-site or remote,
    the rest of the United States remote only, nothing abroad** — and the
    second clause is a hard filter because they asked for it to be. An on-site
    role in another state is a move, not a commute.

    This overrode an earlier reading, and the earlier one is worth keeping
    visible because it is right in general: *which part* of the US a posting is
    in is normally a ranking question, and `locality.rank` already orders Bay
    Area above California above the rest. Excluding on region hides a Texan
    posting the owner would love in order to keep a Californian one they would
    not. That trade is the owner's to make, and they made it — so it is a
    filter here, and `remote_outside_california=False` (or
    `SEARCH_REMOTE_OUTSIDE_CALIFORNIA=false`) restores ranking-only behaviour
    without a code change.

    ## A location that says neither

    Until 2026-12-24 a posting whose city no rule recognizes, or that gave no
    location, passed: silence is not evidence. The owner then made the rule
    "california anymode and us remote only", so a posting has to say one of
    the two. `SEARCH_UNSTATED_LOCATION=true` brings the maybes back.

    The cost is that a Californian city missing from the hand-written lists
    in `locality.py` is a job not shown. 143 of 205 did not classify from a
    bare name once, so a city found missing belongs on those lists.
    """
    unstated = get_settings().search_unstated_location
    if not profile.location or (unstated and not posting.location and not posting.country_code):
        # Nothing to contradict, so do not exclude on a guess.
        return True

    # The profile's own location decides whether this US-shaped reading applies
    # at all. `locality.py` is explicit that it answers one owner's question —
    # United States only, California first — so a profile located outside it
    # gets no opinion from this filter rather than a wrong one.
    if not is_domestic(locality_of(profile.location)):
        return True

    if remote_outside_california is None:
        remote_outside_california = get_settings().search_remote_outside_california
    # The one statement of the area, which the feed and the chat search read
    # too. This used to be its own copy, and it disagreed with the feed on 107
    # postings: it kept an unrecognized place, the feed dropped it.
    return (
        area_exclusion(
            posting.location,
            title=posting.title,
            description=posting.description_raw,
            remote_outside_california=remote_outside_california,
            allow_unknown_location=unstated,
            country_code=posting.country_code,
            state_code=posting.state_code,
            is_remote=posting.is_remote,
            offices=office_facts(posting.locations_json),
        )
        is None
    )


def eligibility_of(posting: Posting) -> PostingEligibility:
    """What this posting states about authorization. See `matching.eligibility`.

    One reading, used by both filters below and by the feed, because two
    readings of the same sentences would eventually disagree — and the one the
    owner sees on the card would stop being the one that decided whether the
    card is there at all.
    """
    reading = read_posting(posting.description_raw)
    if posting.ats_type != "dice":
        return reading
    evidence = tuple(item for item in reading.evidence if not item.claim.startswith("sponsorship_"))
    if posting.willing_to_sponsor is None:
        return replace(reading, sponsorship=Sponsorship.UNSTATED, evidence=evidence)
    sponsorship = Sponsorship.AVAILABLE if posting.willing_to_sponsor else Sponsorship.UNAVAILABLE
    hint = (
        "Dice lists sponsorship as available."
        if posting.willing_to_sponsor
        else "Dice lists sponsorship as unavailable."
    )
    return replace(
        reading,
        sponsorship=sponsorship,
        evidence=(*evidence, Evidence.of(f"sponsorship_{sponsorship.value}", hint)),
    )


def sponsorship_ok(
    profile: Profile, posting: Posting, *, eligibility: PostingEligibility | None = None
) -> bool:
    """Exclude postings that rule out sponsorship when the owner needs it.

    Only an *explicit refusal* excludes. Three things are deliberately not a
    refusal, and each was getting the wrong answer before:

    - **Silence.** A posting that never mentions sponsorship has said nothing.
      §2.2's caution about work authorization applies to reading as much as to
      answering, so nothing is concluded from an absence.
    - **Ambiguity.** "Candidates with or without sponsorship requirements may
      apply" contains the substring `without sponsorship`, and the old pattern
      excluded on it — hiding the postings that go furthest out of their way to
      say sponsorship is not a barrier.
    - **A contradiction.** A posting that both refuses and offers has not
      established a refusal, and a hard filter needs one.

    Conversely a *negated* refusal now excludes, which is the commonest English
    phrasing and the one the literal pattern list could not see: "We do not
    offer visa sponsorship" matched nothing at all.
    """
    if not profile.needs_sponsorship:
        return True
    read = eligibility or eligibility_of(posting)
    return read.sponsorship is not Sponsorship.UNAVAILABLE


def citizenship_ok(
    profile: Profile, posting: Posting, *, eligibility: PostingEligibility | None = None
) -> bool:
    """Exclude postings restricted to a citizenship the owner does not hold.

    A separate filter from `sponsorship_ok` because it is a separate fact.
    "US citizens only" is not a statement about sponsorship: a permanent
    resident needs no sponsorship and still fails it, and no employer
    generosity fixes it. Read through the sponsorship filter it was invisible.

    **An unstated profile never excludes.** `citizenship_status` is NULL on
    every existing row, and dropping a posting on a field nobody filled in
    would hide jobs the owner may well be eligible for. The restriction is
    surfaced instead — `eligibility.PostingEligibility` carries the sentence,
    and the feed shows it. Silence on the owner's side is not a disqualification
    any more than silence on the posting's side is a clearance.
    """
    read = eligibility or eligibility_of(posting)
    if read.citizenship is Citizenship.UNSTATED:
        return True
    if profile.citizenship_status is None:
        return True

    status = profile.citizenship_status
    if status == CitizenshipStatus.US_CITIZEN.value:
        return True
    # A permanent resident passes a citizens-*or-residents* posting and fails a
    # citizens-only one. That distinction is the whole reason the two verdicts
    # are separate values rather than one "restricted" flag.
    return (
        read.citizenship is Citizenship.CITIZENS_OR_RESIDENTS_ONLY
        and status == CitizenshipStatus.PERMANENT_RESIDENT.value
    )


def clearance_ok(posting: Posting) -> bool:
    """Exclude roles requiring a clearance. The owner either has one or does
    not, and the profile has no field claiming one — so this always excludes
    rather than guessing."""
    return not _CLEARANCE_RE.search(posting.description_raw or "")


def experience_of(posting: Posting) -> PostingExperience:
    """What the posting demands in years. See `matching/experience.py`."""
    return read_experience(posting.description_raw)


def experience_ok(
    posting: Posting,
    max_years: int | None,
    *,
    demand: PostingExperience | None = None,
) -> bool:
    """Whether the posting's *mandatory* years demand is within the owner's bound.

    Three things this deliberately does not do:

    - **It never excludes on a preferred demand.** "8+ years preferred" is the
      posting saying the requirement is optional, and a filter that dropped it
      anyway would be overruling the employer. That half is visible in
      `rubric.py` instead, where it lowers a dimension rather than hiding a job.
    - **It never excludes on an ambiguous one**, for the reason
      `eligibility.py` gives at length: a hard filter needs evidence, and a
      years line under no heading at all is not evidence about how firm it is.
    - **It never infers the bound from the résumé.** `max_years` is the owner's
      stated limit (CLAUDE.md §1 — a search filter is their input, not a
      reading of their profile). NULL means do not filter on experience, which
      is what every existing profile gets.
    """
    if max_years is None:
        return True
    minimum = (demand or experience_of(posting)).mandatory_minimum
    return minimum is None or minimum <= max_years


def seniority_ok(posting: Posting, target: str | None, *, tolerance: int = 1) -> bool:
    """Whether the posting's level is within `tolerance` rungs of `target`."""
    if not target:
        return True
    advertised = detect_seniority(" ".join(filter(None, [posting.title, posting.location])))
    if advertised is None:
        return True

    order = [level for level, _ in SENIORITY_LEVELS]
    try:
        distance = abs(order.index(advertised) - order.index(target))
    except ValueError:
        return True
    return distance <= tolerance


def apply_filters(
    profile: Profile,
    posting: Posting,
    *,
    target_seniority: str | None = None,
    max_required_experience_years: int | None = None,
    experience: PostingExperience | None = None,
    require_open: bool = True,
) -> FilterResult:
    """Run every hard filter, collecting all reasons rather than the first.

    `target_seniority` falls back to the profile's own rung. It lives here
    rather than in `score_and_store` so that every caller of the hard filters
    gets it — until this existed no production path set a target at all, so
    `seniority_ok` returned True in every real run and the rung filter was
    reachable only from the benchmark. NULL still means "do not filter on
    level".
    """
    if target_seniority is None:
        target_seniority = profile.target_seniority
    if max_required_experience_years is None:
        max_required_experience_years = profile.max_required_experience_years

    reasons: list[str] = []

    if require_open and posting.closed_at is not None:
        reasons.append("posting is closed")
    if not location_matches(profile, posting):
        reasons.append(f"location {posting.location!r} is outside the search area")
    # Read once and handed to both: `eligibility_of` scans the description, and
    # this runs over every posting in the corpus on every rescore.
    authorization = eligibility_of(posting)
    if not sponsorship_ok(profile, posting, eligibility=authorization):
        reasons.append("posting states it cannot sponsor and the profile needs sponsorship")
    if not citizenship_ok(profile, posting, eligibility=authorization):
        reasons.append(f"posting is restricted to {authorization.restriction()}")
    if not clearance_ok(posting):
        reasons.append("posting requires a security clearance")
    if not seniority_ok(posting, target_seniority):
        reasons.append(f"seniority mismatch for target {target_seniority!r}")
    # Read only when there is a bound to check it against, and accepted from
    # the caller when it has already read it — `score_posting` needs the same
    # reading for the card whether or not a bound is set.
    #
    # Measured at 178µs per posting, so 2.7s over the 14,892 crawled postings
    # in the owner's database: small beside the 15.9s `eligibility_of` above it
    # already costs, and entirely wasted on the common case of no bound set.
    demanded = experience
    if demanded is None and max_required_experience_years is not None:
        demanded = experience_of(posting)
    if demanded is not None and not experience_ok(
        posting, max_required_experience_years, demand=demanded
    ):
        reasons.append(
            f"posting requires {demanded.mandatory_minimum}+ years of experience, "
            f"above the {max_required_experience_years}-year limit"
        )

    return FilterResult(passed=not reasons, reasons=reasons, eligibility=authorization)
