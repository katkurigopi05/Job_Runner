"""What a line says was done, so a rewrite may not say something else was.

"Deployed Python scripts" for "Tested Python scripts" trades one word for
another, so a count of added words passes it. Read by `scope.enlarges`.

A word table. A verb in no group is not judged, and neither is which thing each
of two actions was done to.
"""

from __future__ import annotations

import re

#: Verbs a line may trade for one another. A verb may sit in more than one.
_GROUPS_TEXT = (
    "build develop create write implement code engineer construct assemble produce author "
    "program rebuild add introduce make",
    "design architect",
    "test validate verify check exercise",
    "review audit inspect check verify",
    "deploy ship release launch",
    "maintain operate run administer manage",
    "lead manage direct head own oversee supervise spearhead drive coordinate",
    "fix debug resolve repair correct troubleshoot solve",
    "improve optimize optimise enhance speed accelerate reduce cut shorten lower raise "
    "increase boost streamline tune simplify refine",
    "analyze analyse study research investigate evaluate examine assess compare measure "
    "explore profile benchmark",
    "automate schedule",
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
)
_IRREGULAR = {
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
#: Nouns made from a verb. Said "of" something, they say it was done:
#: "deployment of the site", but not "deployment manifests".
_NOUN_ENDINGS = ("ment", "ments", "ion", "ions", "ation", "ations")
_IRREGULAR_NOUNS = {"maintenance": "maintain", "analysis": "analyze", "analyses": "analyze"}

_WORD = re.compile(r"[a-z]+")
#: Before one of these a plain form is a verb: "helped design and build".
_VERB_FOLLOWS = re.compile(
    r"(?:^|[,;:]|\b(?:to|and|or|then|that|which|who|help|helped|helping))\s*$"
)
_OF = re.compile(r"\s+of\b")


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


def new_actions(original: str, candidate: str, ignoring: frozenset[str]) -> tuple[str, ...]:
    """Verbs of `candidate` that say something was done which `original` does not say.

    `ignoring` holds words that are part of a tool's or a practice's name.
    """
    said = {verb for _, verb in _done_in(original)}
    allowed = said.union(*(group for group in _GROUPS if group & said))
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


def _done_in(text: str) -> tuple[tuple[str, str], ...]:
    """Each verb `text` uses to say what was done, as written and in its plain form."""
    lowered = text.lower().lstrip("-•* \t")
    found: list[tuple[str, str]] = []
    for match in _WORD.finditer(lowered):
        word = match.group(0)
        if word in _DONE:
            found = [*found, (word, _DONE[word])]
        elif word in _VERBS and _VERB_FOLLOWS.search(lowered[: match.start()][-12:]):
            found = [*found, (word, word)]
        elif word in _NOUNS and _OF.match(lowered[match.end() :]):
            found = [*found, (word, _NOUNS[word])]
    return tuple(found)
