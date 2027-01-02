"""Where a posting is, read from the free text a board wrote it in.

The owner's search is United States only, California first. That is two
questions and this answers both: `locality_of` classifies a location string,
and `rank` orders the classes. Nothing here scores — §1 keeps the filter and
the score apart, and a Texan posting the owner would love should still rank
above a Californian one they would not.

## Why this is not a keyword list

The obvious version is a list of Bay Area cities and a `"ca" in location`
check, and it is wrong in two directions that matter.

**"CA" is two countries.** `San Jose, CA` is California and `Toronto, ON, CA`
is Canada, both in the same two letters. So country is decided *before* `CA`
is read, and only then can a bare `CA` mean California.

**Substrings match the wrong words.** `"ind" in location` catches India, and
also **Ind**iana, Bloom**ind**gton and **Ind**ependence, MO — three American
places filtered out as Indian ones. Every check here is word-boundaried, and
the two-letter state codes additionally require the comma that precedes them
in an American address, because `OR`, `IN`, `OK`, `HI`, `ME`, `DE` and `LA`
are all ordinary English words that appear in job postings.

`Vancouver, WA` is the case that decides the order of the rules: Vancouver is
a Canadian city and Washington is an American state, so an explicit state code
has to outrank a city name. Country *names* are checked first, state codes
second, and ambiguous city names last.

## What it cannot do

This reads text, not geography. A posting that says only "Remote" is
`UNKNOWN`, not American — the caller decides whether to keep those, and
`SearchFilters.allow_unknown_location` is where that decision lives. Guessing
would be worse than saying so.
"""

from __future__ import annotations

import re
import unicodedata
from collections import OrderedDict
from enum import StrEnum
from functools import lru_cache
from hashlib import sha256

import structlog

from packages.matching.loosen import Unloosenable, loosened
from packages.matching.pattern_set import PatternSet
from packages.matching.us_mentions import names_us

log = structlog.get_logger(__name__)


class Locality(StrEnum):
    """Where a posting sits relative to the owner's search."""

    BAY_AREA = "bay_area"
    CALIFORNIA = "california"
    UNITED_STATES = "united_states"
    ELSEWHERE = "elsewhere"
    #: No location text at all. No evidence either way, so not a reason to
    #: hide a job.
    UNKNOWN = "unknown"
    #: Location text that no rule here could place. Distinct from `UNKNOWN`
    #: on purpose: across the 66 postings of the first real board sweep,
    #: *every* unplaceable string was foreign — "Mapbox Minsk", "Mapbox UK".
    #: Silence is not evidence; an unrecognized place name is.
    UNPLACED = "unplaced"


#: Ordering for the feed: lower sorts first. `UNKNOWN` sits below anything
#: placed and above anything foreign, which is the honest position for it —
#: worth showing, not worth showing first.
_RANK = {
    Locality.BAY_AREA: 0,
    Locality.CALIFORNIA: 1,
    Locality.UNITED_STATES: 2,
    Locality.UNKNOWN: 3,
    Locality.UNPLACED: 4,
    Locality.ELSEWHERE: 5,
}

#: Everything the owner's search treats as domestic.
US_LOCALITIES = frozenset({Locality.BAY_AREA, Locality.CALIFORNIA, Locality.UNITED_STATES})

#: Words that describe how a job is worked, not where. A location made only
#: of these names no place at all, which is `UNKNOWN` — silence — rather than
#: `UNPLACED`. The distinction matters because `UNPLACED` is treated as
#: probably-foreign, and "Remote" is the commonest way a *domestic* board
#: writes a job the owner most wants to see.
_WORKING_MODE_RE = re.compile(
    r"\b(?:(?:(?:100\s*%|fully)\s*)?remote(?:\s+(?:role|position))?|"
    r"hybrid|on[- ]?site|onsite|in[- ]?office|in[- ]?person|"
    r"work from home|home[- ]?based|wfh|telecommute|virtual|distributed|"
    r"flexible|anywhere|any location|multiple locations|various|"
    # Not a working mode, but no more a place: a placeholder the board left
    # in the field ("N/A", "LOCATION", "HQ"), or a role open everywhere
    # ("Remote, Global"). Read as places they fell to `UNPLACED`.
    r"global|worldwide|n/a|tbd|tba|location|headquarters?|hq|office)\b",
    re.I,
)

#: Punctuation and filler a board leaves between a mode word and nothing else:
#: "Remote - ", "(Remote)", "Remote / Anywhere".
_LOCATION_FILLER_RE = re.compile(r"[\s,;/|()\[\]{}.\-—–:*]+")


#: An explicit on-site marker, which overrides a stray "remote" in the body.
_ONSITE_MARKER_RE = re.compile(r"\b(?:on[- ]?site|onsite|in[- ]?office|hybrid)\b", re.I)

#: Remote proper, as a *location or title* declares it. A subset of
#: `_WORKING_MODE_RE`: "hybrid" and "flexible" describe a mode without
#: promising the owner never has to be in the office.
#: A technical use of remote describes the work, not its working mode.
_REMOTE_WORD = (
    r"remote(?![-\s]+(?:sensing|procedure|access|desktop|monitoring|control|execution)\b)"
)
_REMOTE_RE = re.compile(
    rf"\b(?:{_REMOTE_WORD}|work from home|wfh|telecommute|home[- ]?based|distributed|anywhere)\b",
    re.I,
)

# Remove the denied expression, not the whole description: a different role
# in a separate sentence may have an affirmative remote-work offer.
_REMOTE_DENIAL_RE = re.compile(
    r"\b(?:not|no|never|without|cannot|can't|can’t)(?:[ \t]+[\w'-]+){0,3}[ \t]+"
    r"(?:remote(?:ly)?|work(?:ing)? (?:remotely|from home|from anywhere)|wfh|telecommute|"
    r"home[- ]?based)\b"
    r"|\bnon[- ]remote\b"
    r"|\b(?:remote(?: (?:work|working|roles?|positions?|jobs?))?|work(?:ing)? remotely)"
    r"[ \t]+(?:(?:is|are|will be|would be)[ \t]+)?"
    r"(?:not|never|unavailable|prohibited|forbidden|disallowed)\b",
    re.I,
)

#: Remote as *prose* states it, which is a narrower vocabulary than a location
#: field needs — and the difference is not academic.
#:
#: "distributed" was in the shared pattern and the body was searched with it,
#: so **"distributed systems" made a posting remote**. That phrase is in a
#: large share of backend descriptions, which is exactly the corpus this
#: filter is pointed at; under the search-area rule it silently converted
#: on-site roles in every state into reachable ones. "anywhere" goes the same
#: way: a location field reading "Anywhere" is a declaration, the word in a
#: sentence is not.
#:
#: A location field is a declaration about the job. Prose is not, so it only
#: counts where it says so unambiguously.
#: What prose has to say for a posting to offer remote work: that *this role*
#: is remote (2026-11-04). This replaced `_REMOTE_PROSE_RE`, for which any
#: mention was enough (after "distributed systems" had already been taken out
#: of it, above), and on the owner's 16,251
#: open postings 1,020 on-site roles in other states were kept in the search
#: area that way. The words were a hybrid schedule ("onsite Tuesdays through
#: Fridays, with the flexibility to work remotely on Mondays"), a perk ("Remote
#: workspace stipend"), pay fine print ("Maryland, Colorado, Washington and
#: remote workers"), boilerplate, a scam warning about "remote interviews", an
#: FAA "Remote Pilot Certificate" and LinkedIn's `#LI-Remote` tag. A location
#: or title still declares a working mode with `_REMOTE_RE` alone.
#: Every alternative needs a word or phrase `_DECLARATION_WORDS` lists, which is
#: what lets `_declares_remote` skip a description without one. A new
#: alternative that does not must add its word there.
_REMOTE_DECLARED_RE = re.compile(
    # "This full-time position is remote": up to two words before the noun.
    r"\b(?:this|the)\s+(?:[\w-]+\s+){0,2}(?:role|position|job|opportunity)\s+"
    r"(?:is|can\s+be|will\s+be)\s+(?:a\s+)?"
    r"(?:fully\s+|100%\s+|completely\s+|entirely\s+)?remote\b"
    r"|\b(?:this|it)\s+is\s+a\s+(?:fully\s+|100%\s+|completely\s+)?remote\s+"
    r"(?:role|position|job|opportunity)\b"
    r"|\b(?:work\s+)?location(?:\s+type)?\s*[:\-–]\s*(?:fully\s+|100%\s+)?remote\b"
    r"|\blocation\b[^.\n]{0,60}\(remote\)"
    r"|\bremote\s*:\s*(?:available|yes|eligible|open)\b"
    r"|\b(?:fully|100%|completely|entirely)\s+remote\s+(?:role|position|job|opportunity)\b"
    r"|\bwork\s+(?:remotely\s+)?from\s+anywhere\s+in\s+the\s+(?:us\b|u\.s\.|united\s+states|country)"
    r"|\b(?:can|may|will)\s+be\s+(?:performed|done|worked|based)\s+(?:fully\s+)?remotely\b"
    r"|\bperformed\s+from\s+a\s+remote\s+location\b"
    r"|\b(?:can|may)\s+(?:have|be)\s+(?:a\s+)?(?:hybrid\s+or\s+)?remote\s+(?:work\s+)?"
    r"(?:arrangement|role|position|option)\b"
    r"|\bremote(?:ly)?\s+(?:from\s+)?(?:anywhere\s+)?(?:with)?in\s+the\s+"
    r"(?:us\b|u\.s\.|united\s+states|continental)"
    r"|\b(?:a|an|our)\s+(?:remote[- ]first|fully[- ]remote|fully\s+distributed)\s+"
    r"(?:company|team|organization|organisation)\b"
    r"|\b(?:all\s+)?other\s+locations\s+(?:are|will\s+be)\s+remote\b"
    r"|\b(?:this|the)\s+(?:[\w-]+\s+){0,2}(?:role|position|job)\s+"
    r"(?:offers|allows|includes|supports)\s+(?:fully\s+)?"
    r"(?:remote\s+work|work(?:ing)?\s+(?:from\s+home|remotely)|wfh)\s*[.!]"
    r"|\bhome[- ]based\s+(?:role|position|job|opportunity)\b"
    # An offer that ends its sentence: "You can work remotely.", "WFH is
    # available." Not "work remotely on Mondays" or "Work From Anywhere 4
    # weeks per year", where the sentence goes on to narrow it.
    r"|(?:^|[.!?]\s+|\byou\s+(?:can|may|will|could)\s+)work\s+(?:fully\s+)?"
    r"(?:remotely|from\s+home|from\s+anywhere)\s*[.!]"
    r"|\b(?:wfh|work\s+from\s+home|remote\s+work)\s+(?:is|are)\s+"
    r"(?:available|possible|an\s+option|supported|offered)\s*[.!]",
    re.I,
)

#: "If this role is remote, we have listed the top to the bottom of the range":
#: a pay table, not an offer.
_REMOTE_CONDITIONAL_RE = re.compile(
    r"\bif\s+(?:this|the)\s+(?:role|position|job)\s+is\s+(?:a\s+)?remote\b[^.]*", re.I
)

#: A declaration narrowed to one place, read in the words after it: "remote for
#: candidates within approximately 50 miles of Washington, DC", "This role is
#: remote, based in Dallas". The owner cannot take those from California.
#: "Based in the United States" is not a narrowing.
_REMOTE_REGIONAL_RE = re.compile(
    r"\bwithin\s+(?:approximately\s+|about\s+|roughly\s+)?\d+\s*(?:miles|mi|km)\b"
    r"|\bcommut(?:able|ing)\s+distance\b"
    r"|\bbased\s+(?:in|out\s+of)\s+(?!the\b|us\b|u\.s\.|united\b|any\b)",
    re.I,
)
_REMOTE_REGIONAL_WINDOW = 160

#: What `_REMOTE_DECLARED_RE` cannot match without, in the text it searches:
#: "remote", or "from anywhere", "fully distributed", "from home", "home based",
#: "wfh". That search, 17 alternatives with no common literal, was 1.6 ms a
#: description, and a count of remote jobs read 16,195 of them: 31 s a question
#: (2026-11-27). About three in four descriptions have none of these words. In
#: Rust when built (`pattern_set.py`). Checked on the body the search reads,
#: after the denials are cut, so a phrase the cut leaves joined is still seen.
_DECLARATION_WORDS = PatternSet(
    (re.compile(r"remote|from\s+anywhere|fully\s+distributed|from\s+home|home.based|wfh", re.I),)
)

# Only digests and verdicts survive a call: descriptions can be large, and
# a changed body must be classified again even if its posting id is the same.
_REMOTE_PROSE_CACHE: OrderedDict[bytes, bool] = OrderedDict()
#: Verdicts kept, about 10 MB at this size. It was 4,096, and a count of remote
#: jobs reads 16,195 descriptions (20,573 were open on 2026-11-27), so every
#: entry was evicted before it was asked for again: the second count took as
#: long as the first.
_REMOTE_PROSE_CACHE_SIZE = 65_536


def _screens() -> PatternSet | None:
    """Looser forms of the denial, conditional and declaration patterns, in Rust, or None.

    Each matches wherever its pattern does (`loosen.py` derives them from the
    patterns, so a new alternative is screened too), and the Rust matcher answers
    them in one pass. On the 20,573 open descriptions of 2026-11-27 they matched
    172, 17 and 1,249 where the patterns matched 159, 17 and 1,028, so the two
    cuts and the declaration search run on about one description in sixteen.
    None without the Rust matcher: screened in `re`, they would cost what they save.
    """
    try:
        screens = PatternSet(
            tuple(
                loosened(pattern)
                for pattern in (_REMOTE_DENIAL_RE, _REMOTE_CONDITIONAL_RE, _REMOTE_DECLARED_RE)
            )
        )
    except Unloosenable as error:
        log.warning("locality.remote_screen_unavailable", reason=str(error))
        return None
    return screens if screens.native else None


_SCREENS = _screens()


def _searchable(description: str) -> str | None:
    """The text `_REMOTE_DECLARED_RE` searches, or None where it can find nothing."""
    if _SCREENS is not None:
        denial, conditional, declaration = _SCREENS.found(description)
        if not (denial or conditional):
            return description if declaration else None  # neither cut changes it
        body = _REMOTE_CONDITIONAL_RE.sub(" ", _REMOTE_DENIAL_RE.sub(" ", description))
        return body if _SCREENS.found(body)[2] else None
    body = _REMOTE_CONDITIONAL_RE.sub(" ", _REMOTE_DENIAL_RE.sub(" ", description))
    return body if _DECLARATION_WORDS.found(body)[0] else None


def _declares_remote(description: str) -> bool:
    """Whether a description says this role is remote, anywhere in the country."""
    body = _searchable(description)
    if body is None:
        return False
    return any(
        not _REMOTE_REGIONAL_RE.search(body[found.start() : found.end() + _REMOTE_REGIONAL_WINDOW])
        for found in _REMOTE_DECLARED_RE.finditer(body)
    )


def _prose_reads_as_remote(description: str) -> bool:
    if not description:
        return False
    key = sha256(description.encode("utf-8", errors="surrogatepass")).digest()
    try:
        remote = _REMOTE_PROSE_CACHE.pop(key)
    except KeyError:
        remote = _declares_remote(description)
    _REMOTE_PROSE_CACHE[key] = remote
    if len(_REMOTE_PROSE_CACHE) > _REMOTE_PROSE_CACHE_SIZE:
        _REMOTE_PROSE_CACHE.popitem(last=False)
    return remote


def reads_as_remote(
    *, title: str | None, location: str | None, description: str | None = None
) -> bool:
    """Whether a posting offers remote work.

    One definition, because there were two. The scoring gate read only the
    title and location while the feed also read the body, so the same posting
    could be remote in the feed and on-site to the filter that decides whether
    it is scored at all — and under `reachable` that disagreement is the
    difference between a kept job and a dropped one.

    The body is weaker evidence than a location that says so, so an explicit
    on-site marker in the title or location overrides it: a posting headed
    "Hybrid" whose benefits blurb mentions remote work is not remote.
    """
    decided = remote_by_metadata(title=title, location=location)
    if decided is not None:
        return decided
    return _prose_reads_as_remote(description or "")


def remote_by_metadata(*, title: str | None, location: str | None) -> bool | None:
    """`reads_as_remote` from the title and location alone, or None when the body decides.

    A count over every open posting reads descriptions only for the postings
    this leaves open (`posting_stats`), since most say how they are worked
    where a location field can.
    """
    haystack = f"{title or ''} {location or ''}"
    if _REMOTE_DENIAL_RE.search(haystack):
        return False
    if _REMOTE_RE.search(haystack):
        return True
    if _ONSITE_MARKER_RE.search(haystack):
        return False
    return None


def names_no_place(location: str | None) -> bool:
    """Whether a location string describes only *how* a job is worked.

    "Remote", "Hybrid / Flexible" and "" all name no place. "Remote - EMEA"
    and "Remote — CA" do, and are left for the rules below to classify.
    """
    if not location:
        return True
    stripped = _WORKING_MODE_RE.sub(" ", location)
    return not _LOCATION_FILLER_RE.sub("", stripped)


_BAY_AREA_CITIES = (
    "san francisco",
    "sf",
    "bay area",
    "silicon valley",
    "palo alto",
    "menlo park",
    "mountain view",
    "sunnyvale",
    "santa clara",
    "san jose",
    "cupertino",
    "redwood city",
    "san mateo",
    "foster city",
    "burlingame",
    "millbrae",
    "belmont",
    "san carlos",
    "los altos",
    "campbell",
    "milpitas",
    "fremont",
    "hayward",
    "oakland",
    "berkeley",
    "emeryville",
    "alameda",
    "san leandro",
    "richmond",
    "walnut creek",
    "pleasanton",
    "livermore",
    "san ramon",
    "concord",
    "novato",
    "san rafael",
    "sausalito",
    "south san francisco",
    "brisbane",
    "daly city",
    "santa cruz",
)

_CALIFORNIA_CITIES = (
    "los angeles",
    "san diego",
    "sacramento",
    "irvine",
    "san bernardino",
    "long beach",
    "anaheim",
    "santa monica",
    "pasadena",
    "burbank",
    "culver city",
    "el segundo",
    "costa mesa",
    "carlsbad",
    "fresno",
    "bakersfield",
    "san luis obispo",
    "santa barbara",
    "ventura",
    "riverside",
    "torrance",
    "glendale",
    "sunnyvale",
    "playa vista",
    "marina del rey",
    "west hollywood",
    "half moon bay",
    "rancho santa margarita",
    "san juan capistrano",
    "aliso viejo",
    "apple valley",
    "baldwin park",
    "beverly hills",
    "buena park",
    "cathedral city",
    "chino hills",
    "chula vista",
    "citrus heights",
    "diamond bar",
    "downtown la",
    "el cajon",
    "el monte",
    "elk grove",
    "foster city",
    "fountain valley",
    "garden grove",
    "huntington beach",
    "huntington park",
    "la habra",
    "la mesa",
    "la mirada",
    "laguna niguel",
    "lake elsinore",
    "lake forest",
    "los altos",
    "los gatos",
    "manhattan beach",
    "menlo park",
    "mission viejo",
    "monterey park",
    "moreno valley",
    "morgan hill",
    "morro bay",
    "national city",
    "newport beach",
    "palm desert",
    "palm springs",
    "paso robles",
    "pico rivera",
    "pleasant hill",
    "rancho cordova",
    "rancho cucamonga",
    "redondo beach",
    "san bruno",
    "san carlos",
    "san clemente",
    "san gabriel",
    "san marcos",
    "santa ana",
    "santa clarita",
    "santa cruz",
    "santa maria",
    "simi valley",
    "south gate",
    "thousand oaks",
    "union city",
    "walnut creek",
    "west covina",
    "yorba linda",
    "yuba city",
    "alhambra",
    "arcadia",
    "atascadero",
    "azusa",
    "bellflower",
    "camarillo",
    "cerritos",
    "chico",
    "clovis",
    "colton",
    "compton",
    "covina",
    "downey",
    "encinitas",
    "escondido",
    "eureka",
    "fontana",
    "fullerton",
    "gardena",
    "gilroy",
    "glendora",
    "hanford",
    "hawthorne",
    "hemet",
    "hesperia",
    "indio",
    "inglewood",
    "livermore",
    "lodi",
    "lompoc",
    "lynwood",
    "madera",
    "menifee",
    "santa rosa",
    "oceanside",
    "manteca",
    "merced",
    "modesto",
    "montebello",
    "monterey",
    "murrieta",
    "napa",
    "oakley",
    "oxnard",
    "palmdale",
    "perris",
    "petaluma",
    "placentia",
    "pomona",
    "poway",
    "redding",
    "redlands",
    "rialto",
    "rocklin",
    "rosemead",
    "salinas",
    "seaside",
    "sonoma",
    "stockton",
    "temecula",
    "tracy",
    "truckee",
    "tulare",
    "turlock",
    "tustin",
    "upland",
    "vacaville",
    "vallejo",
    "victorville",
    "visalia",
    "watsonville",
    "whittier",
    "yucaipa",
)

#: Deliberately **not** in the list above, though each is a real Californian
#: city. A bare name here reads more often as somewhere else, and a false
#: positive is the expensive direction: it puts a foreign or out-of-state role
#: in a feed whose whole point is that on-site means California.
#:
#: - `Dublin` — Ireland, and Dublin, Ohio, are both likelier on a job board.
#: - `Ontario` — the Canadian province.
#: - `Orange`, `Commerce`, `Industry`, `Paramount`, `Vista` — ordinary words.
#: - `Fairfield`, `Norwalk`, `Westminster`, `Lakewood`, `Roseville`, `Folsom`,
#:   `Danville`, `Brentwood`, `Antioch`, `Cypress`, `Woodland`, `Carson`,
#:   `Martinez`, `Davis`, `Pittsburg` — each names a better-known place in
#:   another state or country.
#:
#: All of them classify correctly the moment a board writes ", CA", which is
#: how the smaller ones are almost always written. This is a decision, not an
#: omission — adding one needs a reason the bare name reads Californian.
_AMBIGUOUS_CALIFORNIA_CITIES = (
    "dublin",
    "ontario",
    "orange",
    "commerce",
    "industry",
    "paramount",
    "vista",
    "fairfield",
    "norwalk",
    "westminster",
    "lakewood",
    "roseville",
    "folsom",
    "danville",
    "brentwood",
    "antioch",
    "cypress",
    "woodland",
    "carson",
    "martinez",
    "davis",
    "pittsburg",
)

#: Country names and non-US subdivision codes. Unambiguous enough to decide
#: the question before anything else is read.
_NON_US_MARKERS = (
    r"canada",
    r"united kingdom",
    r"england",
    r"scotland",
    r"wales",
    r"ireland",
    r"india",
    r"germany",
    r"france",
    r"spain",
    r"portugal",
    r"netherlands",
    r"belgium",
    r"switzerland",
    r"austria",
    r"poland",
    r"romania",
    r"czechia",
    r"czech republic",
    r"hungary",
    r"sweden",
    r"norway",
    r"denmark",
    r"finland",
    r"italy",
    r"greece",
    r"israel",
    r"turkey",
    r"japan",
    r"china",
    r"singapore",
    r"australia",
    r"new zealand",
    r"brazil",
    r"mexico",
    r"argentina",
    r"chile",
    r"colombia",
    r"south africa",
    r"nigeria",
    r"kenya",
    r"egypt",
    r"philippines",
    r"indonesia",
    r"vietnam",
    r"thailand",
    r"malaysia",
    r"pakistan",
    r"bangladesh",
    r"sri lanka",
    r"south korea",
    r"korea",
    r"taiwan",
    r"hong kong",
    r"emirates",
    r"uae",
    r"saudi",
    r"qatar",
    r"u\.k\.",
    r"uk",
    r"emea",
    r"apac",
    # Asia-Pacific and Japan, as sales regions are named. One posting in the
    # owner's corpus is located just "APJ".
    r"apj",
    r"latam",
    r"cemea",
    # Added after a real crawl put "Sr. Manager, Finance Transformation —
    # Costa Rica" near the top of the owner's match feed. Absent from the list,
    # it classified as UNPLACED rather than ELSEWHERE, and UNPLACED passes the
    # hard filter by design.
    #
    # **Four countries are deliberately not here**, because their names are
    # American places and rule 1 runs before any US state *name* is read:
    # `georgia` (Savannah, Georgia), `panama` (Panama City, FL), `lebanon`
    # (Lebanon, PA / NH) and `jordan`. A comma-position state code rescues
    # each of those, but a spelled-out state name does not, so adding them
    # would hide American postings to catch rare foreign ones.
    r"costa rica",
    r"ukraine",
    r"peru",
    r"uruguay",
    r"ecuador",
    r"guatemala",
    r"dominican republic",
    r"morocco",
    r"tunisia",
    r"ghana",
    r"uganda",
    r"tanzania",
    r"kuwait",
    r"bahrain",
    r"oman",
    r"nepal",
    r"iceland",
    r"estonia",
    r"latvia",
    r"lithuania",
    r"slovakia",
    r"slovenia",
    r"croatia",
    r"serbia",
    r"bulgaria",
    r"cyprus",
    r"malta",
    r"luxembourg",
    r"armenia",
    r"azerbaijan",
    r"kazakhstan",
    r"uzbekistan",
    r"el salvador",
    r"venezuela",
    r"libya",
    r"deutschland",
    # Canadian provinces by name. Bare `Ontario` is also a Californian city,
    # and an address says which: `Ontario, CA` carries a state code, and an
    # explicit US signal outranks a name here. Read alone, the province is far
    # the likelier, and as `UNPLACED` it was kept.
    r"ontario",
    r"british columbia",
    r"alberta",
    r"quebec",
    r"nova scotia",
    r"manitoba",
    r"saskatchewan",
    r"new brunswick",
    r"newfoundland",
    # Continents and trading blocs, the same kind of marker as `emea` and
    # `apac` above. Two Synthesia roles located simply `Europe` sat in the
    # owner's top ten after the country list was extended, because a continent
    # is not a country and nothing here was reading it.
    #
    # `Worldwide`, `Global`, `International` and `Anywhere` are deliberately
    # **not** here. They describe a role open to the owner as much as to
    # anyone, and `_REMOTE_RE` already treats `anywhere` as remote. Excluding
    # them would drop jobs that are genuinely available.
    #
    # `South America` and `Central America` are safe despite containing
    # "America": the match is word-boundaried on the whole phrase, and
    # `_US_COUNTRY_RE` needs `united states`, `usa` or a bare `us`.
    r"europe",
    r"asia",
    r"africa",
    r"oceania",
    r"middle east",
    r"nordics",
    r"scandinavia",
    r"benelux",
    r"iberia",
    r"balkans",
    r"baltics",
    r"south america",
    r"central america",
    r"latin america",
    r"caribbean",
)

_NON_US_RE = re.compile(r"\b(?:" + "|".join(_NON_US_MARKERS) + r")\b", re.I)

#: Canadian and other non-US subdivision codes, in the same comma position an
#: American state code occupies. `, ON` is Ontario; `, BC` is British Columbia.
_NON_US_SUBDIVISION_RE = re.compile(r",\s*(?:ON|QC|BC|AB|MB|SK|NS|NB|NL|PE|NT|YT|NU)\b")

#: Cities that place a posting abroad, but only once no American state code
#: has claimed it — `Vancouver, WA` is in Washington.
_NON_US_CITIES_RE = re.compile(
    r"\b(?:toronto|vancouver|montreal|montréal|ottawa|calgary|edmonton|winnipeg|halifax|"
    r"waterloo|mississauga|london|dublin|belfast|edinburgh|manchester|bristol|cambridge|"
    r"bengaluru|bangalore|hyderabad|mumbai|pune|chennai|delhi|gurgaon|gurugram|noida|mohali|"
    r"berlin|munich|hamburg|paris|lyon|madrid|barcelona|lisbon|amsterdam|rotterdam|"
    r"brussels|zurich|geneva|vienna|warsaw|krakow|bucharest|prague|budapest|"
    r"stockholm|oslo|copenhagen|helsinki|milan|rome|athens|"
    r"tel aviv|istanbul|dubai|abu dhabi|riyadh|doha|"
    r"tokyo|osaka|beijing|shanghai|shenzhen|seoul|taipei|"
    r"sydney|melbourne|brisbane|perth|auckland|wellington|"
    r"são paulo|sao paulo|rio de janeiro|mexico city|guadalajara|bogota|bogotá|"
    r"buenos aires|santiago|lagos|nairobi|cairo|cape town|johannesburg|"
    r"manila|jakarta|hanoi|bangkok|kuala lumpur|karachi|lahore|dhaka|colombo|"
    r"minsk|kyiv|kiev|moscow|belgrade|zagreb|sofia|tallinn|riga|vilnius|"
    r"frankfurt|heidelberg|cologne|koln|dusseldorf|stuttgart|leipzig|dresden|"
    r"malmo|gothenburg|tampere|espoo|lviv|kharkiv|odesa|canberra|adelaide|"
    r"reykjavik|reykjanesbaer|brussel|antwerp|ghent|basel|lausanne|"
    r"cdmx\d*|monterrey|sao jose dos campos|one[- ]north|"
    r"wuxi|rungis|limonest|penang|manaus|toulouse|ho chi minh city|vadodara|hangzhou|"
    r"bandung|kaohsiung|hsinchu|yokohama|suzhou|ahmedabad|"
    # Literal gaps in the 2026-11-18 location audit (see test_location_area).
    r"chihuahua|dlf cybercity 12b|cork|ranjangaon|baja|guangzhou|gratkorn|regina)\b",
    re.I,
)

#: State code to full name, so a search for one finds the other.
#:
#: Employers write the same place both ways — "San Francisco, CA" and "San
#: Francisco, California" sit side by side in this corpus — so a location
#: filter that knows only the form the owner typed silently drops half the
#: matches. The module already carries both vocabularies for *classification*;
#: this is the same knowledge in the form a *search* needs.
#:
#: DC is included because postings write it as a state.
STATE_BY_CODE: dict[str, str] = {
    "AL": "alabama",
    "AK": "alaska",
    "AZ": "arizona",
    "AR": "arkansas",
    "CA": "california",
    "CO": "colorado",
    "CT": "connecticut",
    "DE": "delaware",
    "DC": "district of columbia",
    "FL": "florida",
    "GA": "georgia",
    "HI": "hawaii",
    "ID": "idaho",
    "IL": "illinois",
    "IN": "indiana",
    "IA": "iowa",
    "KS": "kansas",
    "KY": "kentucky",
    "LA": "louisiana",
    "ME": "maine",
    "MD": "maryland",
    "MA": "massachusetts",
    "MI": "michigan",
    "MN": "minnesota",
    "MS": "mississippi",
    "MO": "missouri",
    "MT": "montana",
    "NE": "nebraska",
    "NV": "nevada",
    "NH": "new hampshire",
    "NJ": "new jersey",
    "NM": "new mexico",
    "NY": "new york",
    "NC": "north carolina",
    "ND": "north dakota",
    "OH": "ohio",
    "OK": "oklahoma",
    "OR": "oregon",
    "PA": "pennsylvania",
    "RI": "rhode island",
    "SC": "south carolina",
    "SD": "south dakota",
    "TN": "tennessee",
    "TX": "texas",
    "UT": "utah",
    "VT": "vermont",
    "VA": "virginia",
    "WA": "washington",
    "WV": "west virginia",
    "WI": "wisconsin",
    "WY": "wyoming",
}

#: The reverse, built rather than typed twice.
CODE_BY_STATE: dict[str, str] = {name: code for code, name in STATE_BY_CODE.items()}


def is_us_state(term: str) -> bool:
    """Whether `term` names a US state, by either spelling."""
    cleaned = term.strip().lower()
    return cleaned.upper() in STATE_BY_CODE or cleaned in CODE_BY_STATE


def location_aliases(term: str) -> tuple[str, ...]:
    """Every spelling of `term` a posting might use, including `term` itself.

    "CA" yields ("ca", "california"); "California" yields ("california", "ca").
    Anything that is not a US state is returned unchanged — this widens a
    search, it does not reinterpret it.
    """
    cleaned = term.strip().lower()
    if not cleaned:
        return ()
    if (name := STATE_BY_CODE.get(cleaned.upper())) is not None:
        return (cleaned, name)
    if (code := CODE_BY_STATE.get(cleaned)) is not None:
        return (cleaned, code.lower())
    return (cleaned,)


_US_STATE_CODES = (
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
)

#: A state code only counts where an American address puts it — after the
#: comma that follows the city. Bare `OR` is the word "or".
_US_STATE_CODE_RE = re.compile(r",\s*(" + "|".join(_US_STATE_CODES) + r")\b")

#: Multi-word names first so the alternation prefers "new york" over "new".
_US_STATE_NAMES = (
    "new hampshire",
    "new jersey",
    "new mexico",
    "new york",
    "north carolina",
    "north dakota",
    "rhode island",
    "south carolina",
    "south dakota",
    "west virginia",
    "district of columbia",
    "alabama",
    "alaska",
    "arizona",
    "arkansas",
    "colorado",
    "connecticut",
    "delaware",
    "florida",
    "georgia",
    "hawaii",
    "idaho",
    "illinois",
    "indiana",
    "iowa",
    "kansas",
    "kentucky",
    "louisiana",
    "maine",
    "maryland",
    "massachusetts",
    "michigan",
    "minnesota",
    "mississippi",
    "missouri",
    "montana",
    "nebraska",
    "nevada",
    "ohio",
    "oklahoma",
    "oregon",
    "pennsylvania",
    "tennessee",
    "texas",
    "utah",
    "vermont",
    "virginia",
    "washington",
    "wisconsin",
    "wyoming",
)

_US_STATE_NAME_RE = re.compile(r"\b(?:" + "|".join(_US_STATE_NAMES) + r")\b", re.I)

_US_COUNTRY_RE = re.compile(
    r"(?<![a-z])(?:united[- ]states|usa|u\.s\.a\.?|u\.s\.?|us|usca)(?![a-z])", re.I
)

_US_COUNTRY_SUFFIX = r"(?i:united[- ]states(?: of america)?|usa|u\.s\.a\.?|u\.s\.?|us)"
_US_COUNTRY_SUFFIX_RE = re.compile(r"(?<![^\s,–—-])" + _US_COUNTRY_SUFFIX + r"\Z")
_US_STATE_SUFFIX_RE = re.compile(
    r"(?<![^\s,–—-])(?:"
    + "|".join(_US_STATE_CODES)
    + r"|(?i:california|"
    + "|".join(_US_STATE_NAMES)
    + r"))\Z"
)

_US_COUNTY_NAMES = frozenset(
    {"nassau", "suffolk", "westchester", "dutchess", "fairfield", "palm beach", "litchfield"}
)
_CALIFORNIA_COUNTIES = frozenset(
    {
        "alameda",
        "alpine",
        "amador",
        "butte",
        "calaveras",
        "colusa",
        "contra costa",
        "del norte",
        "el dorado",
        "fresno",
        "glenn",
        "humboldt",
        "imperial",
        "inyo",
        "kern",
        "kings",
        "lake",
        "lassen",
        "los angeles",
        "madera",
        "marin",
        "mariposa",
        "mendocino",
        "merced",
        "modoc",
        "mono",
        "monterey",
        "napa",
        "nevada",
        "orange",
        "placer",
        "plumas",
        "riverside",
        "sacramento",
        "san benito",
        "san bernardino",
        "san diego",
        "san francisco",
        "san joaquin",
        "san luis obispo",
        "san mateo",
        "santa barbara",
        "santa clara",
        "santa cruz",
        "shasta",
        "sierra",
        "siskiyou",
        "solano",
        "sonoma",
        "stanislaus",
        "sutter",
        "tehama",
        "trinity",
        "tulare",
        "tuolumne",
        "ventura",
        "yolo",
        "yuba",
    }
)

#: Boards very often write only the city — "Austin", "Seattle" — with no state
#: and no country. Without these the commonest form of American location is
#: `UNPLACED` and a US-only search throws away most of its own results.
#:
#: Checked *after* the state codes, which is what settles the shared names:
#: `Cambridge, MA` and `Manchester, NH` are American by their state code
#: before the city is read, and a bare "Cambridge" stays foreign.
_US_CITIES = (
    "new york city",
    "nyc",
    "brooklyn",
    "manhattan",
    "queens",
    "seattle",
    "bellevue",
    "redmond",
    "tacoma",
    "spokane",
    "austin",
    "dallas",
    "houston",
    "san antonio",
    "fort worth",
    "plano",
    "denver",
    "boulder",
    "colorado springs",
    "aurora",
    "boston",
    "somerville",
    "waltham",
    "burlington",
    "chicago",
    "evanston",
    "naperville",
    "atlanta",
    "alpharetta",
    "savannah",
    "portland",
    "eugene",
    "beaverton",
    "hillsboro",
    "phoenix",
    "scottsdale",
    "tempe",
    "mesa",
    "tucson",
    "miami",
    "orlando",
    "tampa",
    "jacksonville",
    "fort lauderdale",
    "nashville",
    "memphis",
    "knoxville",
    "chattanooga",
    "philadelphia",
    "pittsburgh",
    "harrisburg",
    "salt lake city",
    "provo",
    "park city",
    "lehi",
    "minneapolis",
    "st paul",
    "saint paul",
    "rochester",
    "detroit",
    "ann arbor",
    "grand rapids",
    "raleigh",
    "durham",
    "chapel hill",
    "charlotte",
    "winston-salem",
    "columbus",
    "cleveland",
    "cincinnati",
    "dayton",
    "kansas city",
    "st louis",
    "saint louis",
    "omaha",
    "wichita",
    "richland",
    "des moines",
    "las vegas",
    "reno",
    "henderson",
    "baltimore",
    "annapolis",
    "bethesda",
    "arlington",
    "alexandria",
    "reston",
    "washington dc",
    "washington, d.c.",
    "d.c.",
    "new orleans",
    "baton rouge",
    "birmingham",
    "huntsville",
    "indianapolis",
    "louisville",
    "milwaukee",
    "madison",
    "albuquerque",
    "boise",
    "anchorage",
    "honolulu",
    "virginia beach",
    "norfolk",
    "charleston",
    "greenville",
    "hartford",
    "stamford",
    "new haven",
    "providence",
    "princeton",
    "hoboken",
    "jersey city",
    "newark",
    "cape coral",
    "fort wayne",
    "grand prairie",
    "little rock",
    "newport news",
    "overland park",
    "sandy springs",
    "sioux city",
    "sioux falls",
    "winston salem",
    "amarillo",
    "bentonville",
    "broomfield",
    "brownsville",
    "cary",
    "chandler",
    "chesapeake",
    "fayetteville",
    "frisco",
    "garland",
    "gilbert",
    "greensboro",
    "herndon",
    "irving",
    "kirkland",
    "lansing",
    "laredo",
    "littleton",
    "lubbock",
    "mckinney",
    "mclean",
    "peoria",
    "springfield",
    "tallahassee",
    "tysons",
    "yonkers",
)

_US_CITY_RE = re.compile(r"\b(?:" + "|".join(re.escape(c) for c in _US_CITIES) + r")\b", re.I)

#: City codes boards use in a list ("SF, SEA, NYC, CHI"), matched uppercase on
#: the original text. `SEA` and `AUS` are left out: Southeast Asia, Australia.
_US_CITY_CODE_RE = re.compile(r"\b(?:CHI|NYC|ATL|BOS|DFW|PDX|PHX|DEN)\b")

_CALIFORNIA_RE = re.compile(r"\bcalifornia\b", re.I)
_CALIFORNIA_CODE_RE = re.compile(r"\bCA\b")

_BAY_AREA_RE = re.compile(r"\b(?:" + "|".join(_BAY_AREA_CITIES) + r")\b", re.I)


def bay_area_place_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Original-text spans of Bay Area names already recognized by this module.

    A caller that has classified a question as Bay Area can consume these
    names as place constraints while retaining their surfaces for ranking.
    This is vocabulary lookup, not another locality decision: country and
    state precedence still belongs to `locality_of`. Match the original text
    so Unicode normalization cannot shift the offsets used to remove a span.
    """
    return tuple(match.span() for match in _BAY_AREA_RE.finditer(text))


_CALIFORNIA_CITY_RE = re.compile(r"\b(?:" + "|".join(_CALIFORNIA_CITIES) + r")\b", re.I)


def california_city_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Like `bay_area_place_spans`, for the state's other unambiguous cities."""
    return tuple(match.span() for match in _CALIFORNIA_CITY_RE.finditer(text))


#: A state code where a board puts one without the comma: `Remote - OR`,
#: `Remote (AZ)`, `UT - Cottonwood Heights`. Uppercase and anchored to those
#: shapes, because `OR` and `IN` are words. `CA` is left out: `Remote - CA` is
#: as often Canada, and the comma rules already decide `CA`.
_US_STATE_CODE_LOOSE_RE = re.compile(
    r"(?:\b(?i:remote|hybrid|on-?site)\s*[-–—:(]\s*|^)("
    + "|".join(code for code in _US_STATE_CODES if code != "CA")
    + r")(?:\s*[-–—)]|\s*$)"
)

#: A foreign city beside its own ISO country code, where that code is also an
#: American state's: `Toronto, CA`, `CA-Toronto`, `Berlin, DE`, `Tel Aviv, IL`,
#: `Bangalore, IN`. Read the usual way the code wins and the posting lands in
#: California, Delaware, Illinois or Indiana. Only these pairs, so `Dublin, CA`
#: (a Bay Area city) and `Paris, TX` keep their American meaning.
_COLLIDING_COUNTRY_CITIES = {
    "CA": "toronto|vancouver|montreal|ottawa|calgary|edmonton|winnipeg|halifax|"
    "waterloo|kitchener|mississauga|quebec city",
    "DE": "berlin|munich|hamburg|frankfurt|cologne|koln|dusseldorf|stuttgart|"
    "heidelberg|leipzig|dresden",
    "IN": "bengaluru|bangalore|hyderabad|mumbai|pune|chennai|delhi|new delhi|"
    "gurgaon|gurugram|noida",
    "IL": "tel aviv|jerusalem|haifa|herzliya",
    "CO": "bogota|medellin",
    "AR": "buenos aires",
}
_COLLIDING_COUNTRY_RE = re.compile(
    "|".join(
        rf"(?i:\b(?:{cities})\b)\s*[,/\-–—]\s*{code}\b|\b{code}\s*[-–—]\s*(?i:(?:{cities})\b)"
        for code, cities in _COLLIDING_COUNTRY_CITIES.items()
    )
)

#: A foreign ISO alpha-3 code leading the field: `CRI - Remote` is Costa Rica.
_FOREIGN_ALPHA3_RE = re.compile(
    r"^\(?(?:CAN|MEX|CRI|BRA|ARG|COL|CHL|PER|GBR|IRL|DEU|FRA|ESP|PRT|NLD|BEL|POL|"
    r"SWE|NOR|DNK|FIN|CHE|AUT|ITA|IND|SGP|JPN|KOR|CHN|AUS|NZL|ISR|ARE|ZAF|"
    r"MYS|ROU|PHL|TWN|LUX)\b"
)

#: Source country codes in Workday location fields: `Glasgow (GB) - Zonda`,
#: `GB Chester`, `PH, Taguig`, and `Uxbridge - GB`. Only uppercase codes in
#: address positions, and no code shared with a US state (CA/DE/ID/IN/etc.).
#: An explicit American office still wins, as with country names below.
_FOREIGN_LOCATION_CODES = (
    "AE|AU|AT|BE|BG|BR|CH|CL|CN|CR|CZ|DK|ES|FI|FR|GB|GR|HK|HU|IE|IT|JP|KR|"
    "MX|MY|NG|NL|NO|NZ|PE|PH|PK|PL|PT|RO|RU|SA|SE|SG|TH|TR|TW|UA|VN|ZA|LY|VE|GY"
)
_FOREIGN_LOCATION_CODE_RE = re.compile(
    rf"^(?:{_FOREIGN_LOCATION_CODES})\s*[,\-–—]\s*\S|^GB\s+\S"
    rf"|\((?:{_FOREIGN_LOCATION_CODES})\)"
    rf"|(?:,|\s[-–—])\s*(?:{_FOREIGN_LOCATION_CODES}|GBR)\s*$"
)

#: "St. Louis" is "st louis" in the city list.
_ABBREVIATION_RE = re.compile(r"\b(st|ft|mt)\.", re.I)


def _fold(location: str) -> str:
    """Accents off, so `Zürich` and `Malmö` meet `zurich` and `malmo`."""
    decomposed = unicodedata.normalize("NFKD", location)
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return _ABBREVIATION_RE.sub(r"\1", plain)


def _us_state_codes(original: str) -> set[str]:
    return set(_US_STATE_CODE_RE.findall(original)) | set(_US_STATE_CODE_LOOSE_RE.findall(original))


def _is_california(text: str, original: str) -> bool:
    return bool(_CALIFORNIA_RE.search(text) or _CALIFORNIA_CODE_RE.search(original))


@lru_cache(maxsize=4096)
def _us_region_before_country(location: str) -> Locality | None:
    """Read a state qualifier or a recognizable city, county, country address."""
    country = _US_COUNTRY_SUFFIX_RE.search(location)
    if country is None:
        return None
    prefix = location[: country.start()]
    address = prefix.rstrip().rstrip(",–—-").rstrip()
    state = _US_STATE_SUFFIX_RE.search(address)
    if state is not None:
        if state[0].lower() not in {"ca", "california"}:
            return Locality.UNITED_STATES
        if _BAY_AREA_RE.search(address[: state.start()]):
            return Locality.BAY_AREA
        return Locality.CALIFORNIA

    fields = prefix.split(",")
    if len(fields) != 3 or fields[2].strip():
        return None
    city, county = (field.strip().lower() for field in fields[:2])
    if (
        not city
        or _BAY_AREA_RE.search(city)
        or _CALIFORNIA_CITY_RE.search(city)
        or city in _AMBIGUOUS_CALIFORNIA_CITIES
    ):
        return None
    if county in _US_COUNTY_NAMES or (
        county.endswith(" county") and county.removesuffix(" county") not in _CALIFORNIA_COUNTIES
    ):
        return Locality.UNITED_STATES
    return None


#: More places than the database holds: 22,618 on 2026-12-26. Smaller than that,
#: a read of every posting in one order evicts each place before it comes round.
PLACES_KEPT = 65_536


# A full match set repeats the same board locations across many titles.
# Cache only these pure, bounded classifications, never posting bodies.
@lru_cache(maxsize=PLACES_KEPT)
def locality_of(location: str | None) -> Locality:
    """Classify a posting's location string.

    Rule order is the whole design; see the module docstring for why it is
    this order and not a more obvious one.
    """
    original = _fold((location or "").strip())
    # Silence, and its close cousin: text that names a working mode and no
    # place. Both are "no evidence about where", which is what `UNKNOWN`
    # means. Falling through would reach `UNPLACED` and read a bare "Remote"
    # as probably-foreign.
    if names_no_place(original):
        return Locality.UNKNOWN

    qualified = _us_region_before_country(original)
    if qualified is not None:
        return qualified

    text = original.lower()

    # 1. An explicit foreign country or subdivision settles it, before `CA`
    #    can be misread as California.
    # A foreign *subdivision* code is decisive and has no escape. `Toronto,
    # ON, CA` ends in the same two letters as a Californian address, and the
    # province is the half that means something.
    if _NON_US_SUBDIVISION_RE.search(original):
        return Locality.ELSEWHERE
    # The same for a city beside its own country's code when that code is also
    # a state's, and for a country's alpha-3 code at the head of the field.
    if _COLLIDING_COUNTRY_RE.search(original) or _FOREIGN_ALPHA3_RE.search(original):
        return Locality.ELSEWHERE

    # A foreign *country name* can share a posting with an American one —
    # "Remote - US or Canada" is a job the owner can take — so that yields to
    # an explicit US signal. A bare "CA" is not one of those signals here:
    # inside a Canadian address it is the country, not the state.
    if (_NON_US_RE.search(text) or _FOREIGN_LOCATION_CODE_RE.search(original)) and not (
        _us_state_codes(original) or _CALIFORNIA_RE.search(text) or _US_COUNTRY_RE.search(text)
    ):
        return Locality.ELSEWHERE

    # 2. An explicit non-Californian state code settles it before any city
    #    name is read. `Newark, NJ` and `Richmond, VA` both share a name with
    #    a Bay Area city, and the state is the half that means something —
    #    the same rule that keeps `Vancouver, WA` out of Canada.
    codes = _us_state_codes(original)
    if codes and "CA" not in codes:
        return Locality.UNITED_STATES

    # 3. California, at the finest grain the string supports.
    if _BAY_AREA_RE.search(text):
        return Locality.BAY_AREA
    if _is_california(text, original) or _CALIFORNIA_CITY_RE.search(text):
        return Locality.CALIFORNIA

    # 4. Anywhere else in the United States.
    if (
        codes
        or _US_STATE_NAME_RE.search(text)
        or _US_COUNTRY_RE.search(text)
        or _US_CITY_RE.search(text)
        or _US_CITY_CODE_RE.search(original)
    ):
        return Locality.UNITED_STATES

    # 5. A foreign city, now that no American state has claimed the string.
    if _NON_US_CITIES_RE.search(text):
        return Locality.ELSEWHERE

    return Locality.UNPLACED


def explicit_place_name(text: str) -> str | None:
    """One complete known place; trailing constraints must not disappear.

    Reuse the classifier's vocabulary, but require a full match rather than
    treating a recognized city somewhere in arbitrary prose as the whole place.
    """
    clean = _fold(text.strip())
    clean = re.sub(r"^the\s+", "", clean, flags=re.I)
    if clean.upper() in STATE_BY_CODE:
        return STATE_BY_CODE[clean.upper()].title()
    if _US_COUNTRY_RE.fullmatch(clean):
        return "United States"
    patterns = (
        _BAY_AREA_RE,
        _CALIFORNIA_RE,
        _CALIFORNIA_CITY_RE,
        _US_STATE_NAME_RE,
        _US_CITY_RE,
        _NON_US_RE,
        _NON_US_CITIES_RE,
    )
    if not any(pattern.fullmatch(clean) for pattern in patterns):
        return None
    if clean.casefold() in {"bay area", "silicon valley"}:
        return "Bay Area"
    if clean.casefold() == "sf":
        return "San Francisco"
    return clean.upper() if len(clean) <= 3 else clean.title()


#: US macro-regions that are unambiguously *not* California. "West Coast",
#: "Pacific" and "Southwest" are deliberately absent — each can include
#: California, and under the on-site rule a wrong exclusion hides exactly the
#: jobs the owner most wants.
_NON_CA_US_REGION_RE = re.compile(
    r"\b(?:northeast|north east|new england|mid[- ]?atlantic|midwest|mid west|"
    r"great lakes|southeast|south east|gulf coast|east coast|tri[- ]state)\b",
    re.I,
)


@lru_cache(maxsize=4096)
def names_us_region(location: str | None) -> bool:
    """Whether a domestic location says *which part* of the country it is in.

    `locality_of` answers "is this the United States", and returns
    `UNITED_STATES` for both `Austin, TX` and a bare `United States`. Those are
    different facts, and the on-site rule turns on the difference: the first
    names a place the owner will not commute to, the second names no place at
    all and is no more evidence than silence.

    Getting this wrong is not theoretical — a bare `United States` was dropped
    as "on-site outside California" purely because nothing in the string said
    remote.
    """
    if not location:
        return False
    # Read as `locality_of` reads it, or the two disagree: "St. Louis" and
    # "UT - Cottonwood Heights" were American there and named no region here,
    # so on-site roles in Missouri and Utah were kept as if remote.
    location = _fold(location.strip())
    return bool(
        _us_region_before_country(location)
        or _us_state_codes(location)
        or _US_STATE_NAME_RE.search(location)
        or _US_CITY_RE.search(location)
        or _US_CITY_CODE_RE.search(location)
        or _BAY_AREA_RE.search(location)
        or _CALIFORNIA_CITY_RE.search(location)
        or _CALIFORNIA_RE.search(location)
        or _NON_CA_US_REGION_RE.search(location)
    )


def rank(locality: Locality) -> int:
    """Feed order: Bay Area, then California, then the rest of the US."""
    return _RANK[locality]


def is_domestic(locality: Locality) -> bool:
    """Whether this counts as inside the owner's search area."""
    return locality in US_LOCALITIES


#: Where the owner will work on-site. California only — everywhere else in the
#: United States has to be remote, because a job in another state is a move,
#: not a commute.
ONSITE_LOCALITIES = frozenset({Locality.BAY_AREA, Locality.CALIFORNIA})


def onsite_ok(locality: Locality) -> bool:
    """Whether the owner would take a role sited here without it being remote."""
    return locality in ONSITE_LOCALITIES


def reachable(locality: Locality, *, remote: bool) -> bool:
    """Whether the owner's standing search area covers this posting.

    The area is one sentence — *California in any working mode, the rest of
    the United States remote only, nothing abroad* — and this is the whole of
    it. Three classes and the reasoning for each:

    - **California** is reachable either way. It is the one place an on-site
      role costs nothing to accept.
    - **Elsewhere in the US** is reachable only remotely. This is the half
      that was missing: without it a filter that already refused Frankfurt
      happily kept an on-site role in Chicago, which the owner cannot take
      for the same reason.
    - **Abroad** is never reachable, remote or not. `Remote (India only)` and
      `Canada - Remote (ON, AB, BC)` are remote jobs the owner is not eligible
      for, so remoteness must not be allowed to override the region — the bug
      this function replaces.

    `UNKNOWN` and `UNPLACED` are both kept, and only `ELSEWHERE` — an explicit
    foreign signal — excludes.

    `UNPLACED` used to be dropped here, on the class docstring's evidence that
    every unplaceable string in an early sweep was foreign. Two things
    overturned that. A later crawl of the full registry extended the foreign
    vocabulary by thirty-odd countries plus continents and trading blocs, so
    most of what used to land in `UNPLACED` now lands in `ELSEWHERE` where it
    belongs — which leaves `UNPLACED` meaning something much closer to "a town
    nobody listed". And the hand-written city lists turned out to be missing
    143 of 205 Californian cities, so dropping `UNPLACED` made every gap in
    them a silently discarded job. The lists are far longer now; the point is
    that this no longer depends on their being complete.

    A posting whose city no rule recognizes should be ranked down, not hidden.
    Callers that would rather be strict have `allow_unknown_location`.

    `area_exclusion` applies this to each office a posting lists. It is the
    caller everything goes through; nothing should read the area another way.
    """
    if not is_domestic(locality):
        # UNKNOWN and UNPLACED included: neither is evidence about where this
        # is, and a hard filter should not guess. ELSEWHERE is the one class
        # that carries real evidence, and it is handled by the caller.
        return locality is not Locality.ELSEWHERE
    return remote or onsite_ok(locality)


#: Office separators. A capitalized `OR` after a comma or before the US
#: country suffix can be Oregon.
_LOCATION_SEPARATOR_RE = re.compile(
    r"\s*(?:;|\||•|\n|(?<!,)\s+(?:or|OR(?![ \t,–—-]{1,16}" + _US_COUNTRY_SUFFIX + r"\b))\s+)\s*"
)
_US_OFFICE_SEPARATOR_RE = re.compile(r"(?<=,)[ \t]{0,16}(" + _US_COUNTRY_SUFFIX + r")[ \t]{0,16},")


def locations_in(location: str | None) -> list[str]:
    """The offices a location field lists, one per entry.

    "San Francisco, CA; Pittsburgh, PA; Toronto, ON" is three places, and a
    posting is open to the owner when any one of them is. Read as one string,
    the Ontario code decided the whole thing and the San Francisco office was
    dropped as foreign.
    """
    offices = []
    for part in _LOCATION_SEPARATOR_RE.split(location or ""):
        part = part.strip(" ,")
        if not part:
            continue
        # Some boards separate full US addresses with commas as well.
        start = 0
        if _US_COUNTRY_SUFFIX_RE.search(part):
            for country in _US_OFFICE_SEPARATOR_RE.finditer(part):
                offices.append(part[start : country.end(1)].strip())
                start = country.end()
        tail = part[start:].strip()
        # A repeated bare country at the end adds no office.
        if not start or not _US_COUNTRY_SUFFIX_RE.fullmatch(tail):
            offices.append(tail)
    return offices


@lru_cache(maxsize=4096)
def names_bay_area_office(location: str | None, *, title: str | None) -> bool:
    """Positive Bay Area evidence, using the area rule's office/title reading.

    A US-remote location is not a Bay Area office. Multiple offices use the
    same split and locality classifier as `area_exclusion`. A title can place
    a job only when the location field names no place, just as it can exclude
    one abroad there; an explicit location always takes precedence.
    """
    parts = locations_in(location)
    if any(locality_of(part) is Locality.BAY_AREA for part in parts):
        return True
    return all(names_no_place(part) for part in parts) and locality_of(title) is Locality.BAY_AREA


def bay_area_city_names(text: str) -> tuple[str, ...]:
    """Canonical complete city names, excluding regional labels."""
    names = []
    for match in _BAY_AREA_RE.finditer(_fold(text)):
        name = match.group().casefold()
        if name in {"bay area", "silicon valley"}:
            continue
        name = "san francisco" if name == "sf" else name
        if name not in names:
            names.append(name)
    return tuple(names)


def california_city_names(text: str) -> tuple[str, ...]:
    """Like `bay_area_city_names`, for the state's other unambiguous cities."""
    found = (match.group().casefold() for match in _CALIFORNIA_CITY_RE.finditer(_fold(text)))
    return tuple(dict.fromkeys(found))


def names_city_office(location: str | None, *, title: str | None, cities: tuple[str, ...]) -> bool:
    """Match a complete city in an eligible office; location outranks title."""

    def matches(part: str | None) -> bool:
        named = {*bay_area_city_names(part or ""), *california_city_names(part or "")}
        return locality_of(part) in (Locality.BAY_AREA, Locality.CALIFORNIA) and bool(
            named & set(cities)
        )

    parts = locations_in(location)
    if any(matches(part) for part in parts):
        return True
    return all(names_no_place(part) for part in parts) and matches(title)


@lru_cache(maxsize=4096)
def has_unplaced_location(location: str | None) -> bool:
    """No listed office supplies a recognized place (including an empty field).

    These remain in the standing area. An explicit region filter counts their
    omission rather than guessing that an unknown office lies in that region.
    """
    return all(
        locality_of(part) in {Locality.UNKNOWN, Locality.UNPLACED}
        for part in locations_in(location)
    )


def wholly_abroad(location: str | None) -> bool:
    """Every office the location lists is explicitly outside the United States.

    Stricter than `area_exclusion`, which also excludes on-site jobs in other
    states: this is the rule for *not storing* a posting, so it needs positive
    evidence that no part of it is American. A field that names no place, a
    part no rule recognizes ("2 Locations"), or a bare name shared with a
    Californian city ("Dublin", `_AMBIGUOUS_CALIFORNIA_CITIES`) is not that
    evidence, and one American office keeps the whole posting.
    """
    parts = locations_in(location)
    if not parts:
        return False
    for part in parts:
        if locality_of(part) is not Locality.ELSEWHERE:
            return False
        if _fold(part).strip(" .").lower() in _AMBIGUOUS_CALIFORNIA_CITIES:
            return False
    return True


#: Canadian province and territory codes. None is a US state's.
_CANADIAN_REGION_CODES = frozenset(
    {"ab", "bc", "mb", "nb", "nl", "ns", "nt", "nu", "on", "pe", "qc", "sk", "yt"}
)


def _canada_by_its_parts(parts: list[str]) -> bool:
    """A bare "CA" listed beside a Canadian province code is the country.

    Iron Mountain writes country | region | city: "CA | BC | Burnaby | 5566
    Trapp Avenue" read as California, since each entry is judged on its own
    and "CA" alone is the state. "US | CA | San Jose" lists no province.
    """
    codes = {part.strip().lower() for part in parts}
    return "ca" in codes and bool(codes & _CANADIAN_REGION_CODES)


#: How the reasons a description can undo end: it may say "fully remote", or name the US.
_ONSITE_ELSEWHERE = " is on-site outside California"
_SAYS_NEITHER = " names no California office and does not say remote"
_NAMES_NO_COUNTRY = " says remote and nothing in the posting names the US"


def prose_can_keep(reason: str) -> bool:
    """Whether the posting's description, read next, could still admit it."""
    return reason.endswith((_ONSITE_ELSEWHERE, _SAYS_NEITHER, _NAMES_NO_COUNTRY))


def area_exclusion(
    location: str | None,
    *,
    title: str | None,
    description: str | None,
    remote_outside_california: bool,
    allow_unknown_location: bool = True,
    country_code: str | None = None,
    state_code: str | None = None,
    is_remote: bool | None = None,
    offices: tuple[tuple[str, str | None, str | None, bool | None], ...] = (),
) -> str | None:
    """Why the owner's search area leaves a posting out, or None to keep it.

    The one statement of the area, used by the scoring gate
    (`filters.location_matches`), the feed (`search.matches`), the chat
    search (`retrieve`), the counts and the skill graph.

    Owner, 2026-12-24: California in any working mode, and the rest of the
    United States remote only. `allow_unknown_location=False` is that rule,
    and what every caller passes (`Settings.search_unstated_location`): a
    posting has to say one of the two. True also keeps the maybes, "United
    States" with no word on remote and a place no rule recognizes, which is
    how the crawler decides what to store.
    """
    strict = remote_outside_california and not allow_unknown_location
    reason = _explicit_exclusion(
        location,
        title=title,
        description=description,
        remote_outside_california=remote_outside_california,
        allow_unknown_location=allow_unknown_location or strict,
        country_code=country_code,
        state_code=state_code,
        is_remote=is_remote,
        offices=offices,
    )
    if reason is not None or not strict:
        return reason
    if _states_the_area(
        location,
        title=title,
        description=description,
        country_code=country_code,
        state_code=state_code,
        is_remote=is_remote,
        offices=offices,
    ):
        return None
    bare = remote_without_a_place(title, location, is_remote)
    return f"location {location!r}{_NAMES_NO_COUNTRY if bare else _SAYS_NEITHER}"


def _states_the_area(
    location: str | None,
    *,
    title: str | None,
    description: str | None,
    country_code: str | None,
    state_code: str | None,
    is_remote: bool | None,
    offices: tuple[tuple[str, str | None, str | None, bool | None], ...],
) -> bool:
    """Whether the posting says California, or says remote in the United States.

    Workday's "2 Locations" counts, by the owner's word (2026-11-05): a job
    listed at several offices will take any of them. The board's own remote
    field counts when it says yes and the title and location do not say
    on-site or hybrid; when it says no, only the location can say otherwise.
    A place that is only "Remote" needs the US named somewhere in the posting.
    """
    if names_california_office(location, title=title) or names_several_offices(location):
        return True
    states = [(country_code, state_code), *((office[1], office[2]) for office in offices)]
    if ("US", "CA") in states:
        return True
    parts = locations_in(location)
    # "United States" with the office in the title: "Data Scientist | San Diego, CA".
    only_the_country = bool(parts) and all(_US_COUNTRY_SUFFIX_RE.fullmatch(part) for part in parts)
    if only_the_country and locality_of(title) in ONSITE_LOCALITIES:
        return True
    declared = is_remote is True and remote_by_metadata(title=title, location=location) is not False
    prose = None if is_remote is False else description
    if country_code == "US" and (
        declared or reads_as_remote(title=title, location=location, description=prose)
    ):
        return True
    if all(names_no_place(part) for part in parts):
        remote = declared or reads_as_remote(title=title, location=location, description=prose)
        return remote and (
            any(country == "US" for country, _ in states)
            or names_us(title)
            or names_us(description)
        )
    return _remote_in_us(parts, title=title, description=prose, declared=declared)


def _explicit_exclusion(
    location: str | None,
    *,
    title: str | None,
    description: str | None,
    remote_outside_california: bool,
    allow_unknown_location: bool,
    country_code: str | None = None,
    state_code: str | None = None,
    is_remote: bool | None = None,
    offices: tuple[tuple[str, str | None, str | None, bool | None], ...] = (),
) -> str | None:
    """Why a posting's own words put it outside the area, or None.

    Each listed office is judged with `reachable`, and the posting is kept
    when any office is in the area:

    - **An office in the area keeps it**, whatever else is listed.
    - **Otherwise an explicit signal excludes it**: on-site in another state,
      or abroad.
    - **Otherwise it is kept.** A place no rule recognizes (`UNPLACED`, such
      as "Remote (North America)") is not evidence of being abroad, and
      neither is a field that names no place. `allow_unknown_location=False`
      is the strict reading, and drops both.
    """
    if offices:
        remote_option = any(
            names_no_place(raw) and reads_as_remote(title=None, location=raw)
            for raw, _, _, _ in offices
        )
        reasons = []
        for raw, country, state, remote in offices:
            if country is None and _COVERS_US_RE.search(raw):
                return None
            if country is None and locality_of(raw) in {Locality.UNKNOWN, Locality.UNPLACED}:
                continue
            reason = _explicit_exclusion(
                raw,
                title=title,
                description=description,
                remote_outside_california=remote_outside_california,
                allow_unknown_location=allow_unknown_location,
                country_code=country,
                state_code=state,
                is_remote=True if remote_option and country == "US" else remote,
            )
            if reason is None:
                return None
            reasons.append(reason)
        if reasons:
            return next(
                (reason for reason in reasons if reason.endswith(_ONSITE_ELSEWHERE)),
                reasons[0],
            )
    if country_code is not None:
        if country_code != "US":
            return f"location {location!r} is outside the United States"
        if state_code is not None:
            remote = (
                is_remote
                if is_remote is not None
                else reads_as_remote(title=title, location=location, description=description)
            )
            if state_code != "CA" and remote_outside_california and not remote:
                return f"location {location!r}{_ONSITE_ELSEWHERE}"
            return None
        # The source names the country but does not settle its region. Use
        # recognizable US geography for the region; do not let an ambiguous
        # foreign city vocabulary overrule that explicit country.
        if locality_of(location) is Locality.ELSEWHERE:
            return None
    parts = locations_in(location)
    if _canada_by_its_parts(parts):
        return f"location {location!r} is outside the United States"
    # "Houston, TX or Remote": the remote option names no place of its own and
    # sits beside American offices, so it is remote within the country they
    # name. Beside only foreign ones ("Toronto or Remote") it gains nothing,
    # because the offices it would attach to are not reachable anyway.
    remote_option = any(
        names_no_place(part) and reads_as_remote(title=None, location=part) for part in parts
    )
    onsite_elsewhere = abroad = unplaced = False
    for part in parts:
        where = locality_of(part)
        if where is Locality.UNKNOWN:
            continue
        if where is Locality.UNPLACED:
            # "Home Based - Americas; Home based - EMEA": the first is open here.
            if _COVERS_US_RE.search(part):
                return None
            unplaced = True
            continue
        # A bare "United States" names no region, so it is no more on-site
        # somewhere than silence is; `Austin, TX` names one.
        remote = (
            not remote_outside_california
            or not names_us_region(part)
            or remote_option
            or (
                is_remote
                if is_remote is not None
                else reads_as_remote(title=title, location=part, description=description)
            )
        )
        if reachable(where, remote=remote):
            return None
        if where is Locality.ELSEWHERE:
            abroad = True
        else:
            onsite_elsewhere = True
    if onsite_elsewhere:
        return f"location {location!r}{_ONSITE_ELSEWHERE}"
    if abroad:
        return f"location {location!r} is outside the United States"
    # The field named no place at all, and some boards write "Hybrid" or
    # "Remote" there and put the place in the title: "Partner Engineer, Spain".
    # Fifty such titles were kept on the owner's database, one of them among
    # five answers to a question about Kafka. Read only here, where the field
    # is silent, and only for a place abroad: a title is not where a posting
    # says it is on-site in another state.
    if not unplaced and title and locality_of(title) is Locality.ELSEWHERE:
        return f"title {title!r} names a place outside the United States"
    if allow_unknown_location:
        return None
    return "location not recognized" if unplaced else "no location given"


def names_california_office(location: str | None, *, title: str | None) -> bool:
    """An office in California, the Bay Area included, in any working mode.

    Any listed office counts. The title places a job only when the location
    field names no place, as `names_bay_area_office` reads it, and a Canadian
    address written country | province | city ("CA | BC | Burnaby") is not one.
    """
    parts = locations_in(location)
    if _canada_by_its_parts(parts):
        return False
    if any(locality_of(part) in ONSITE_LOCALITIES for part in parts):
        return True
    return all(names_no_place(part) for part in parts) and locality_of(title) in ONSITE_LOCALITIES


#: Workday's summary of a job listed at several offices, which its list omits.
_OFFICE_COUNT_RE = re.compile(r"\d+\s+locations?", re.IGNORECASE)


def names_several_offices(location: str | None) -> bool:
    """Whether the location field only counts offices: Workday's "2 Locations"."""
    parts = locations_in(location)
    return bool(parts) and all(_OFFICE_COUNT_RE.fullmatch(part.strip()) for part in parts)


#: A region a remote job can be worked in from the United States. "Latin
#: America" and "South America" are neither.
_COVERS_US_RE = re.compile(
    r"\bnorth america\b|\bamericas\b|\bn?amer\b|\banywhere in the world\b"
    r"|\b(?:eastern|central|mountain|pacific|[ecmp][sd]?t)\s*time\s*zone",
    re.I,
)

#: Remote work as a location field also writes it. Not read in a title, where
#: "virtual" is a kind of product.
_FROM_HOME_RE = re.compile(
    r"\bvirtual\b|\bwork (?:at|from) home\b|\bhome (?:office|worker|based)\b", re.I
)


def _remote_in_us(
    parts: list[str], *, title: str | None, description: str | None, declared: bool
) -> bool:
    """Whether a job that names a place can be worked remotely from the United States.

    "Remote (United States); Remote (Canada)" can. "Remote - Poland; New York,
    NY" cannot: where some offices say remote, only those count, and a bare
    "Remote" goes with the American office listed beside it. Otherwise the
    whole posting's word, or the employer's own field, covers every office.
    """
    american = [
        part for part in parts if is_domestic(locality_of(part)) or _COVERS_US_RE.search(part)
    ]
    remote = [
        part
        for part in parts
        if reads_as_remote(title=None, location=part) or _FROM_HOME_RE.search(part)
    ]
    if remote:
        bare = any(names_no_place(part) for part in remote)
        return bool(american) and (bare or any(part in remote for part in american))
    if not american:
        return False
    return declared or reads_as_remote(
        title=title, location="; ".join(parts), description=description
    )


def remote_without_a_place(
    title: str | None, location: str | None, is_remote: bool | None = None
) -> bool:
    """Whether the list says remote and names no place ("Remote", "100% Remote").

    Only the job page can say whether such a job is open to the US, so its
    description is read before it is counted or left out.
    """
    says = remote_by_metadata(title=title, location=location)
    remote = says is True or (is_remote is True and says is not False)
    return remote and all(names_no_place(part) for part in locations_in(location))


def may_be_in_area(title: str | None, location: str | None) -> bool:
    """Whether the job page is worth reading for the area: in it, or not yet known."""
    return california_or_us_remote(
        title=title, location=location, description=None
    ) or remote_without_a_place(title, location)


def california_or_us_remote(
    *,
    title: str | None,
    location: str | None,
    description: str | None,
    is_remote: bool | None = None,
) -> bool:
    """The search-area rule (`area_exclusion`) as a yes or no, whatever the settings say.

    It decides what gets Qwen vectors, the expensive part
    (`chunk_vectors.OWNER_AREA`), and which job pages are read first. A no
    from the employer's own field never outranks a location that says remote.
    """
    says_onsite = remote_by_metadata(title=title, location=location) is False
    return (
        area_exclusion(
            location,
            title=title,
            description=None if is_remote is False else description,
            remote_outside_california=True,
            allow_unknown_location=False,
            is_remote=True if is_remote is True and not says_onsite else None,
        )
        is None
    )
