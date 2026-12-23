"""What a line says was done, so a rewrite may not say something else was.

"Deployed Python scripts" for "Tested Python scripts" trades one word for
another, so a count of added words passes it. Read by `scope.enlarges`.

A word table. A verb in no group is not judged.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence

from packages.tailor.guard import stem

#: Verbs a line may trade for one another. A verb may sit in more than one.
_GROUPS_TEXT = (
    "build develop create write implement code engineer construct assemble produce author "
    "program rebuild add introduce make",
    "design architect",
    "test validate verify check exercise",
    "review inspect check verify",
    "audit",
    "deploy ship release launch",
    "maintain operate run administer manage",
    "lead manage direct head own oversee supervise spearhead drive coordinate",
    "fix debug resolve repair correct troubleshoot solve",
    "improve optimize optimise enhance streamline tune simplify refine",
    "improve optimize optimise speed accelerate reduce cut shorten lower decrease",
    "improve raise increase boost",
    "analyze analyse study research investigate evaluate examine assess compare measure "
    "explore profile benchmark",
    "automate",
    "schedule",
    "migrate move port convert upgrade transfer",
    "update revise modify change edit upgrade",
    "teach train mentor coach tutor",
    "train fit tune",
    "monitor track watch observe",
    "secure harden protect encrypt",
    "scale expand extend grow",
    "integrate connect link combine",
    "present report communicate document write",
    "collect gather ingest extract scrape load",
    "clean transform normalize normalise process parse prepare",
    "delete remove purge drop clear erase",
    "log record capture",
    "archive store save",
    "publish",
    "negotiate",
    "hire recruit",
    "found establish start begin launch",
)
_IRREGULAR = {
    "began": "begin",
    "begun": "begin",
    "built": "build",
    "wrote": "write",
    "written": "write",
    "made": "make",
    "making": "make",
    "ran": "run",
    "led": "lead",
    "oversaw": "oversee",
    "drove": "drive",
    "sped": "speed",
    "taught": "teach",
    "grew": "grow",
    "rebuilt": "rebuild",
}
#: Nouns made from a verb. They say it was done unless they describe the next
#: word: "deployment of the site" and "and deployment.", not "deployment manifests".
_NOUN_ENDINGS = ("ment", "ments", "ion", "ions", "ation", "ations")
_IRREGULAR_NOUNS = {
    "maintenance": "maintain",
    "analysis": "analyze",
    "analyses": "analyze",
    "rollout": "deploy",
    "rollouts": "deploy",
}

_WORD = re.compile(r"[a-z]+")
#: Before one of these a plain form is a verb: "helped design and build".
_VERB_FOLLOWS = re.compile(
    r"(?:[,;:]|\b(?:to|and|or|then|that|which|who|help|helped|helping|not|never|did|does|do))\s*$"
)
#: Characters read for it: the longest of those words, and a space or two.
_BEFORE = 12
_STANDS_ALONE = re.compile(r"\s+(?:of|and|or)\b|\s*[.,;:)]|\s*$")
#: "Ran load tests on" for "load tested".
_RAN_TESTS = re.compile(
    r"\b(?:ran|runs?|running)\s{1,4}((?:[a-z]{1,20}\s{1,4})?)tests?\b", re.IGNORECASE
)
#: "The", "for" and the like, which name no thing.
_SHORT = 3


def _forms(verb: str) -> frozenset[str]:
    """The past and -ing forms of a regular verb: "ship" gives "shipped", "shipping"."""
    root = verb.removesuffix("e")
    past = f"{verb[:-1]}ied" if re.search(r"[^aeiou]y$", verb) else f"{root}ed"
    forms = {past, f"{root}ing", f"{verb}ing"}
    if re.search(r"[^aeiou][aeiou][^aeiouwxy]$", verb):
        forms |= {f"{verb}{verb[-1]}ed", f"{verb}{verb[-1]}ing"}
    return frozenset(forms)


_GROUPS = tuple(frozenset(group.split()) for group in _GROUPS_TEXT)
_VERBS = frozenset().union(*_GROUPS)
_DONE = {form: verb for verb in _VERBS for form in _forms(verb)} | _IRREGULAR
_NOUNS = {
    noun: verb
    for verb in _VERBS
    for noun in (verb.removesuffix("e") + ending for ending in _NOUN_ENDINGS)
} | _IRREGULAR_NOUNS


def as_verbs(text: str) -> str:
    """`text` with "ran tests" written as "tested"."""
    return _RAN_TESTS.sub(r"\1tested", text)


def new_actions(original: str, candidate: str, ignoring: frozenset[str]) -> tuple[str, ...]:
    """Verbs of `candidate` that say something was done which `original` does not say.

    `ignoring` holds words that are part of a tool's or a practice's name.
    """
    allowed = _alike(verb for _, verb in _done_in(original))
    return tuple(
        dict.fromkeys(
            word
            for word, verb in _done_in(candidate)
            if verb not in allowed and word not in ignoring
        )
    )


def is_action(word: str) -> bool:
    """Whether `word` says a thing was done, which a repository's files cannot back."""
    return word in _DONE


def same_action(one: str, other: str) -> bool:
    """Whether two words, in any form, may stand in for each other."""
    first, second = _DONE.get(one, one), _DONE.get(other, other)
    return second in _alike((first,))


def swapped_work(clauses: Sequence[str], candidate_clauses: Sequence[str]) -> str | None:
    """A verb the candidate gives to a thing the line did something else to.

    "Tested the exporter and deployed the importer" the other way round has the
    same verbs.
    """
    had = _done_to(clauses)
    for word, verb, things in _done_to(candidate_clauses):
        alike = _alike((verb,))
        own = _things(t for _, was, t in had if was in alike)
        others = _things(t for _, was, t in had if was not in alike)
        if own and things & (others - own) and not things & (own - others):
            return word
    return None


def _things(found: Iterable[frozenset[str]]) -> frozenset[str]:
    return frozenset(thing for things in found for thing in things)


def _done_to(clauses: Sequence[str]) -> tuple[tuple[str, str, frozenset[str]], ...]:
    """Each clause's first verb, as written and plain, and the things after it.

    A verb with nothing after it shares the next one's: "designed and built a
    scanner".
    """
    found: tuple[tuple[str, str, frozenset[str]], ...] = ()
    for clause in reversed(clauses):
        # "Reporting dashboards" is a kind of dashboard more often than work done.
        first = next((done for done in _done_in(clause) if not done[0].endswith("ing")), None)
        if first is None:
            continue
        after = as_verbs(clause).lower().partition(first[0])[2]
        things = frozenset(stem(word) for word in _WORD.findall(after) if len(word) > _SHORT)
        found = ((*first, things or (found[0][2] if found else things)), *found)
    return found


def _alike(verbs: Iterable[str]) -> frozenset[str]:
    said = frozenset(verbs)
    return said.union(*(group for group in _GROUPS if group & said))


def _done_in(text: str) -> Iterator[tuple[str, str]]:
    """Each verb `text` uses to say what was done, as written and in its plain form."""
    lowered = as_verbs(text).lower().lstrip("-•* \t")
    for match in _WORD.finditer(lowered):
        word, start = match.group(0), match.start()
        if word in _DONE:
            yield word, _DONE[word]
        elif word in _VERBS:
            if not start or _VERB_FOLLOWS.search(lowered[max(0, start - _BEFORE) : start]):
                yield word, word
        elif word in _NOUNS and _STANDS_ALONE.match(lowered, match.end()):
            yield word, _NOUNS[word]
