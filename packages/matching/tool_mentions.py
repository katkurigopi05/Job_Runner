"""Whether a question names a product as something a job uses, or as an employer.

Redis, Databricks, MongoDB and Figma are employers in the registry and tools in
other employers' postings. "backend engineer jobs that use Redis" was a search
of Redis's own three postings and found nothing (2027-01-02). How common the
word is cannot tell the two apart; what the question does with it can.
"""

from __future__ import annotations

import re

from packages.matching.skill_vocab import find_skills

_WORD = re.compile(r"[\w+#&'’-]+(?:\.[\w+#]+)*|[?!;:]")
#: What a job does with a tool.
_USES_TEXT = """
use uses used using require requires required requiring need needs needing want wants
know knows knowing mention mentions mentioned mentioning involve involves involving
"""
#: What takes a tool after "with", "in" or "of".
_KNOWING_TEXT = """
experience experienced knowledge familiar familiarity proficient proficiency
skill skills skilled expertise background built
"""
#: After a name, these ask about the employer: "Redis jobs", "is Redis hiring".
_EMPLOYER_AFTER_TEXT = """
job jobs role roles opening openings position positions posting postings
career careers opportunity opportunities hiring
"""
#: These end what a verb before them is about.
_ENDS_TEXT = "at for from about like than that which what who where when how to company companies"

_USES = frozenset(_USES_TEXT.split())
_KNOWING = frozenset(_KNOWING_TEXT.split())
_WORKING = frozenset({"work", "works", "working"})
_JOINS = frozenset({"with", "in", "of"})
_KNOWN_AFTER = frozenset({"experience", "expertise", "knowledge", "skill", "skills"})
_EMPLOYER_AFTER = frozenset(_EMPLOYER_AFTER_TEXT.split())
_ENDS = _EMPLOYER_AFTER | frozenset(_ENDS_TEXT.split()) | frozenset("?!;:")
_OWNER = frozenset({"i", "we", "i'd", "i’d"})
#: How far back a verb can be: "use Kafka, Postgres, Airflow, dbt and Redis".
_REACH = 10


def _words(text: str) -> list[str]:
    return [word.casefold() for word in _WORD.findall(text)]


def _used_at(words: list[str], start: int, end: int, *, is_known_tool: bool) -> bool:
    """Whether the name at `words[start:end]` is what a job uses or asks for."""
    after = words[end] if end < len(words) else ""
    if after in _EMPLOYER_AFTER:
        return False
    if after in _KNOWN_AFTER:
        return True
    for index in range(start - 1, max(-1, start - 1 - _REACH), -1):
        word, before = words[index], words[index - 1] if index else ""
        if word in _USES:
            return before not in _OWNER  # "I need Redis", "I want Stripe"
        if word in _JOINS and (before in _KNOWING or (is_known_tool and before in _WORKING)):
            return True
        if word in _ENDS:
            return False
    return False


def is_named_as_a_tool(name: str, question: str) -> bool:
    """Whether every place `question` says `name` is about using it."""
    wanted, words = _words(name), _words(question)
    width = len(wanted)
    places = [at for at in range(len(words) - width + 1) if words[at : at + width] == wanted]
    is_known_tool = bool(find_skills(name))
    return bool(wanted and places) and all(
        _used_at(words, at, at + width, is_known_tool=is_known_tool) for at in places
    )
