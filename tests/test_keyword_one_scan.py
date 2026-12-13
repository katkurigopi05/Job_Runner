"""`keywords.find_all`: the feed's keywords, with each description read once.

The feed asks every keyword of a search of every posting. `find_all` screens a
description for the whole keyword set in one Rust pass and confirms only the
keywords it may hold, exactly as `find` does. Its answer has to be `find`'s for
each keyword, hit for hit and word for word, with the Rust matcher and without
it, so every case here runs both ways and compares the two.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest

from packages.matching import keywords, pattern_set
from packages.matching.keywords import Hit, find, find_all, parse
from packages.matching.search import SearchFilters, matches
from tests.test_roles import posting

K3 = ("distributed systems", "Python", "machine learning")


@pytest.fixture(params=["rust", "python"])
def mode(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Each test once with the Rust matcher and once with `re` alone.

    A screen is cached per keyword set and keeps the matcher it was built
    with, so the cache is emptied either side of the switch.
    """
    batch_class = request.getfixturevalue("rust_batch_class") if request.param == "rust" else None
    monkeypatch.setattr(pattern_set, "_BATCH_CLASS", batch_class)
    keywords._screen.cache_clear()
    yield request.param
    keywords._screen.cache_clear()


def _both(
    texts: tuple[str, ...], title: str = "Role", description: str = "", location: str = ""
) -> list[Hit | None]:
    """`find_all`'s answer, after checking it is `find`'s for every keyword."""
    item = posting(title=title, description=description, location=location)
    found = find_all(texts, item)
    assert found == [find(parse(text), item) for text in texts]
    return found


def _fields(hit: Hit | None) -> tuple[str, str] | None:
    return None if hit is None else (hit.field, hit.match)


# --- which path answers ---------------------------------------------------------------


@pytest.mark.parametrize(
    "texts", [("Python",), K3, ("c++", "c#", ".net", "node.js"), ("software engineer ai",)]
)
def test_with_the_rust_matcher_real_keyword_sets_are_screened_in_rust(
    mode: str, texts: tuple[str, ...]
) -> None:
    screen = keywords._screen(texts)

    assert (screen.patterns is not None) is (mode == "rust")
    if screen.patterns is not None:
        assert screen.patterns.native


def test_a_keyword_set_builds_its_matcher_once(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[int] = []
    real = pattern_set.PatternSet

    def counting(patterns: Any) -> Any:
        built.append(len(patterns))
        return real(patterns)

    monkeypatch.setattr(keywords, "PatternSet", counting)
    filters = SearchFilters(keywords=K3)
    for number in range(50):
        matches(
            posting(title=f"Role {number}", description="Python and machine learning."), filters
        )

    assert built == [3]


def test_a_description_is_read_once_for_every_keyword(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen = keywords._screen(K3)
    if screen.patterns is None:
        pytest.skip("no screen without the Rust matcher: each keyword is searched in re")
    reads: list[str] = []
    real = type(screen.patterns).found

    def counting(self: Any, text: str) -> list[bool]:
        reads.append(text)
        return real(self, text)

    monkeypatch.setattr(type(screen.patterns), "found", counting)
    found = _both(K3, description="Python for distributed systems and machine learning.")

    assert [hit is not None for hit in found] == [True, True, True]
    assert len(reads) == 1


def test_a_description_is_not_read_when_the_title_and_location_answer(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen = keywords._screen(("python", "remote"))
    if screen.patterns is None:
        pytest.skip("no screen without the Rust matcher")
    monkeypatch.setattr(type(screen.patterns), "found", lambda self, text: pytest.fail("read"))

    found = _both(("python", "remote"), title="Python Engineer", location="Remote", description="x")

    assert [_fields(hit) for hit in found] == [("title", "Python"), ("location", "Remote")]


# --- title, then location, then description, then the role -----------------------------


def test_a_location_hit_comes_before_a_description_hit(mode: str) -> None:
    found = _both(("austin",), location="Austin, TX", description="Our Austin office is new.")
    assert _fields(found[0]) == ("location", "Austin")


def test_a_title_hit_comes_before_a_location_hit(mode: str) -> None:
    found = _both(("austin",), title="Austin Engineer", location="Austin, TX")
    assert _fields(found[0]) == ("title", "Austin")


def test_a_description_hit_needs_neither(mode: str) -> None:
    found = _both(("austin",), location="Remote", description="Our Austin office is new.")
    assert found[0] == Hit("austin", "description", "Our", "Austin", "office is …")


def test_a_role_name_still_finds_its_other_titles(mode: str) -> None:
    found = _both(
        ("software engineer", "software engineer ai"),
        title="Member of Technical Staff, AI",
    )
    assert [_fields(hit) for hit in found] == [
        ("title", "Member of Technical Staff, AI"),
        ("title", "Member of Technical Staff, AI"),
    ]
    assert _both(("software engineer ai",), title="Member of Technical Staff") == [None]


# --- whole words, plurals and symbols ---------------------------------------------------


def test_plurals_and_symbols_match_as_whole_words(mode: str) -> None:
    found = _both(
        ("engineer", "class", "c++", "c#", "c", ".net", "ai"),
        description="Our engineers teach classes in C++ and C#/.NET to maintain containers.",
    )
    assert [_fields(hit) for hit in found] == [
        ("description", "engineers"),
        ("description", "classes"),
        ("description", "C++"),
        ("description", "C#"),
        None,
        ("description", ".NET"),
        None,
    ]


def test_the_screen_rules_a_description_in_only_when_the_words_stand_there(mode: str) -> None:
    """The screens are looser than the patterns ("python" inside "pythonic",
    the words of a phrase far apart): a description they let through is still
    searched as `find` searches it."""
    found = _both(
        ("python", "distributed systems"),
        description="Pythonic code and CPython internals; a distributed team builds systems.",
    )
    assert found == [None, None]


# --- Unicode ----------------------------------------------------------------------------


def test_a_curly_apostrophe_ends_the_word(mode: str) -> None:
    found = _both(("python",), description="Strong Python’s ecosystem knowledge.")
    assert found[0] == Hit("python", "description", "Strong", "Python", "’s ecosystem …")


def test_a_letter_outside_ascii_splits_a_keyword_as_it_splits_the_text(mode: str) -> None:
    found = _both(("naïve",), description="We use naïve Bayes models.")
    assert _fields(found[0]) == ("description", "naïve")


def test_a_non_breaking_space_separates_words(mode: str) -> None:
    found = _both(("machine learning",), description="Applied machine learning at scale.")
    assert found[0] == Hit(
        "machine learning", "description", "Applied", "machine learning", "at scale."
    )


def test_full_width_letters_are_not_ascii_ones(mode: str) -> None:
    assert _both(("python",), description="Ｐｙｔｈｏｎ developer") == [None]
    assert _both(("Ｐｙｔｈｏｎ",), description="Python") == [None]


def test_the_case_partners_python_reads_are_screened_in(mode: str) -> None:
    """`re.IGNORECASE` reads the Kelvin sign as k, the long s as s and the
    dotted capital I as i; a screen that did not would drop a hit."""
    found = _both(
        ("kubernetes", "systems", "machine learning"),
        description="Run KUBERNETES on distributed ſystems; MACHİNE LEARNİNG.",
    )
    assert _fields(found[0]) == ("description", "KUBERNETES")
    assert found[1:] == [None, None]  # read, then not confirmed as the words: as `find`


def test_a_lone_surrogate_falls_back_with_the_same_answer(mode: str) -> None:
    found = _both(("python", "rust"), description="Python \ud800 developer")
    assert _fields(found[0]) == ("description", "Python")
    assert found[1] is None


# --- several keywords -------------------------------------------------------------------


def test_reasons_and_hits_keep_the_keywords_order(mode: str) -> None:
    item = posting(title="Role", description="Kubernetes and Python.", location="")
    filters = SearchFilters(keywords=("python", "golang", "!!!", "kubernetes", "rust"))

    verdict = matches(item, filters)

    assert not verdict.kept
    assert verdict.reasons == [
        "missing keyword 'golang'",
        "missing keyword '!!!'",
        "missing keyword 'rust'",
    ]
    assert [hit.keyword for hit in verdict.hits] == ["python", "kubernetes"]


def test_a_keyword_with_no_words_matches_nothing(mode: str) -> None:
    assert _both(("!!!", "python", ""), description="Python") == [
        None,
        Hit("python", "description", "", "Python", ""),
        None,
    ]
    assert keywords._screen(("!!!",)).patterns is None


# --- the screen is never stricter than find ----------------------------------------------

_ALPHABET = [
    *"pythonmachinelearningdistributedsystemscnetjsai+#.  -/’'SYKI1es",
    "\n",
    " ",
    "ſ",
    "K",
    "ı",
    "İ",
    "\x1c",
    "Ｐ",
    "ï",
    "́",
]
_FUZZ_SETS = [
    ("python",),
    K3,
    ("c++", "c#", ".net", "node.js"),
    ("ai", "sis", "kin"),
    ("software engineer ai", "data scientist"),
]


def test_random_text_gets_finds_answer(mode: str) -> None:
    """Text drawn from the characters `re` and Rust could read differently."""
    rng = random.Random(20261212)
    for _ in range(1500):
        description = "".join(rng.choice(_ALPHABET) for _ in range(rng.randint(0, 60)))
        title = "".join(rng.choice(_ALPHABET) for _ in range(rng.randint(0, 12)))
        location = rng.choice(["", "Remote", description[:8]])
        for texts in _FUZZ_SETS:
            _both(texts, title=title, description=description, location=location)
