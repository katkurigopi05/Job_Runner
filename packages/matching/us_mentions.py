"""Whether a posting names the United States, for a job whose place is only "Remote".

Owner, 2026-12-24: a remote job has to be open to the US, and one that never
mentions it is not shown. The country, a state, a large American city, a US
time zone, and what only a US employer offers or files (a 401(k), a W-2,
E-Verify) all count. Case matters in most of it: "us" is a pronoun, "ABOUT US"
is a heading and "PT" is physical therapy.
"""

from __future__ import annotations

import re

#: Before "US" in a heading set in capitals, these make it the pronoun.
_PRONOUN_BEFORE = (
    *("ABOUT", "AT", "BEHIND", "BY", "CALL", "CHOOSE", "CONTACT", "EMAIL", "FIND", "FOLLOW"),
    *("FOR", "FROM", "HELP", "JOIN", "JOINING", "LET", "LIKE", "MEET", "OF", "ON", "TELL"),
    *("TO", "TRUST", "VISIT", "WHY", "WITH"),
)
_COUNTRY = (
    r"\b[Uu]nited\s[Ss]tates\b|\bUNITED STATES\b|\bU\.\s?S\.|\bUSA\b"
    # "Americans", "America's", "North American"; not Latin, South or Central.
    r"|(?<!\bLatin )(?<!\bSouth )(?<!\bCentral )\bAmerica(?:s|ns?)?\b|"
    + "".join(f"(?<!\\b{word} )" for word in _PRONOUN_BEFORE)
    + r"(?<![\w.&$])US(?![\w&$])"
)
_STATES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Hawaii|"
    "Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|"
    "Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|"
    "New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|"
    "South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|Wisconsin|Wyoming"
)
_CITIES = (
    "NYC|Atlanta|Austin|Bay Area|Boston|Chicago|Dallas|Denver|Houston|Los Angeles|Miami|"
    "Philadelphia|San Diego|San Francisco|Seattle|Silicon Valley"
)
#: "Lubbock, TX". Codes that are also a country's or a province's beside a city
#: ("Berlin, DE", "Tel Aviv, IL", "Mumbai, IN") are left out.
_CITY_AND_STATE = (
    r"\b[A-Z][a-z]+, ?(?:AK|AL|AZ|CT|DC|FL|GA|HI|IA|KS|KY|LA|MD|ME|MI|MN|MO|MS|NC|ND|NE|NH|NJ|NM|"
    r"NV|NY|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VA|VT|WA|WI|WV|WY)\b"
)
_TIME_ZONE = (
    r"\b(?:EST|EDT|CST|CDT|MST|MDT|PST|PDT)\b"
    r"|\b(?:Eastern|Central|Mountain|Pacific|eastern|central|mountain|pacific)"
    r" (?:(?:Standard|Daylight) )?[Tt]ime\b"
)
_ONLY_IN_THE_US = (
    r"\b401 ?\(?[Kk]\)?|\bW-?2\b|\b1099\b|\bE-?Verify\b|\bFMLA\b|\bFLSA\b"
    r"|\b[Pp]rotected [Vv]eteran"
)
_NAMES_US = re.compile(
    "|".join(
        (
            _COUNTRY,
            rf"\b(?:{_STATES}|{_CITIES})\b",
            _CITY_AND_STATE,
            _TIME_ZONE,
            _ONLY_IN_THE_US,
        )
    )
)
#: "Open to candidates outside the US" names the country to leave it out.
_NOT_THE_US = re.compile(
    r"\b(?:outside(?: of)?|except(?: for)?|excluding|not (?:available|open) (?:in|to))"
    r" (?:the )?(?:United States|U\.S\.(?:A\.)?|USA?)(?!\w)",
    re.I,
)


def names_us(text: str | None) -> bool:
    """Whether the text names the United States, or something only found there."""
    if not text:
        return False
    return _NAMES_US.search(_NOT_THE_US.sub(" ", text)) is not None
