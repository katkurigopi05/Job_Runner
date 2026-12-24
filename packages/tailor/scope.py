"""Whether a reworded line claims a wider scope than the owner's own line.

One answer for every one-line change: the line editor, editorial mode and the
save that judges both again (`line_edit._judge`).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from packages.matching.skill_vocab import Skill, find_skills
from packages.tailor.actions import (
    as_verbs,
    is_action,
    new_actions,
    same_action,
    swapped_work,
)
from packages.tailor.aliases import equivalents
from packages.tailor.bullets import _IRREGULAR_PAST
from packages.tailor.figures import _CLAUSE, _LINKING
from packages.tailor.guard import singular, stem
from packages.tailor.practices import affirmed_in, phrases

_WORD = re.compile(r"[a-z]+(?:-[a-z]+)*")
#: Words that widen who, where or how much. New in a line, they are a new claim.
_REACH_TEXT = """
all any every each entire whole full multiple several many numerous various
countless dozens hundreds thousands millions million billion
company companywide company-wide organization organisation organization-wide
organisation-wide enterprise enterprise-wide enterprise-grade firm business
department division global globally worldwide international internationally
national nationally nationwide regional industry industry-wide cross-functional
customer client user stakeholder executive production large large-scale massive
major critical mission-critical business-critical high-traffic high-volume scale
end-to-end full-scale solely alone independently single-handedly entirely
completely always across team teams cross-team
"""
_REACH = frozenset(_REACH_TEXT.split())
#: Words that say the work was shared. Losing one claims all of it.
_SHARED = re.compile(
    r"\b(?:help|assist|contribut|support|participat|collaborat|co-)\w*|\bpart of\b", re.IGNORECASE
)

#: The same, said as the action. What follows it is the shared work. "Help from
#: the data team" and "the support team" are not the owner helping.
_SHARED_ACTION = re.compile(
    r"\b(?:(?:help|assist|support|contribut|participat|collaborat)(?:s|es|ed|e|ing)?"
    r"(?!\s+(?:from|of|team|teams|staff|desk)\b)|co-\w+|part of)\b",
    re.IGNORECASE,
)
#: Words of reach that say the same thing, so one may stand in for another.
_SAME_REACH = (
    frozenset({"multiple", "several", "various"}),
    frozenset({"team", "crew", "squad"}),
    frozenset({"teams", "cross-team", "crews", "squads"}),
    frozenset({"across", "throughout"}),
    frozenset({"each", "every"}),
)
#: "Across two depots" for "at two depots": the count sets the reach.
_COUNTED_ACROSS = re.compile(
    r"\bacross\s+(?:the\s+|all\s+)?(\d+|two|three|four|five|six|seven|eight|nine|ten)\b"
)
#: Words that say a thing was tried, planned or partial, with what may replace
#: each. A list cannot see doubt said in other words ("looked into", "aimed to"),
#: nor a kept word that now qualifies something else ("a pilot of X" and "X
#: during a pilot"), and it refuses "planned" even where the plan was the work.
_DOUBT = (
    (r"whether", r"whether|if"),
    (r"attempt(?:s|ed|ing)?", r"attempt(?:s|ed|ing)?|tried|try|trying"),
    (r"propos(?:es?|ed|ing|als?)", r"propos(?:es?|ed|ing|als?)|suggest\w*|recommend\w*"),
    (r"planned", r"plan(?:s|ned|ning)?"),
    (r"prototyp(?:es?|ed|ing)", r"prototyp(?:es?|ed|ing)|proofs?[ -]of[ -]concept"),
    (r"pilot(?:s|ed|ing)?", r"pilot(?:s|ed|ing)?|trial(?:s|led|ed)?"),
    (r"drafts?", r"draft(?:s|ed|ing)?"),
    (r"partly|partially", r"partly|partially|partial|parts?"),
    (r"some", r"some|certain|a few|part of"),
    (r"only", r"only|just|solely|exclusively|limited to"),
    (
        r"could|can|may|might|able to|capable of",
        r"could|can|may|might|able to|capable of|allow\w*|let|lets|letting|enabl\w*|support\w*",
    ),
)
#: Words that say a thing was not done or not there.
_NOT = re.compile(r"\b(?:not|never|no|without|cannot|nor|neither|none|zero)\b|n['’]t\b")
#: The same said with a verb: "avoided overlaps" for "no overlaps".
_KEPT_OUT = re.compile(r"\b(?:avoid|prevent|eliminat|exclud|block|stop|refus|remov|skip)\w*")
#: Words between "not" and what it denies: "did not store addresses".
_DENIED_WITHIN = 6
_DENIED_CHARS = 120


#: Words that join a sentence and claim nothing, beside `_LINKING`.
_JOINING_TEXT = """
a an and are be been being but containing covering crew during each following
for from help helped helping if including is it its keep keeping kept of or
that their these they this those through throughout to use used uses using via
was were when where whether which while who whose within
"""
_JOINING = _LINKING | frozenset(_JOINING_TEXT.split())
_CONTENT = re.compile(r"[a-z][a-z0-9+#]*(?:-[a-z0-9]+)*")
#: Past forms `stem` cannot undo, for the verbs a line most often joins.
_PLAIN_FORM = {"built": "build", "wrote": "write", "ran": "run", "led": "lead"}
_TWO_WORDS = re.compile(r"([a-z]+) and ([a-z]+)")
_TWO_ACTIONS = re.compile(r"[-•*\s]*([a-z]+) and ([a-z]+)\b")
#: "A simulator that ran offline" for "an offline simulator": the verb joins.
_IT_RAN = re.compile(r"\b(?:that|which)\s+(?:ran|runs?|works?|worked)\b", re.IGNORECASE)
#: Letters two spellings of one word share: "process" and "processing".
_ROOT = 5
#: New words a refusal names.
_NAMED = 4


def enlarges(original: str, candidate: str, evidence: str = "") -> tuple[str, ...]:
    """Each way `candidate` claims more than `original`. Empty when it does not.

    `evidence` is what the line's own linked repository says, which may be
    worked in (§2.1). Word lists, not a reading of the sentence. A refusal
    costs one rewording.
    """
    return (
        *_wider(original, candidate),
        *_unshared(original, candidate),
        *_surer(original, candidate),
        *_denies_otherwise(original, candidate),
        *_done_instead(original, candidate),
        *_second_action(original, candidate),
        *_added(original, candidate, evidence),
    )


def _wider(original: str, candidate: str) -> list[str]:
    """Words of reach the candidate adds."""
    had = set(_WORD.findall(original.lower()))
    known = had | {singular(word) for word in had}
    for same in _SAME_REACH:
        known |= same if known & same else frozenset()
    counted = _COUNTED_ACROSS.search(candidate.lower())
    if counted and re.search(rf"\b{counted.group(1)}\b", original.lower()):
        known.add("across")
    # "Across" last: in "across the company" the other word says what is wrong.
    words = sorted(dict.fromkeys(_WORD.findall(candidate.lower())), key=lambda w: w == "across")
    return [
        f"says {word!r}, which is more than your line says"
        for word in words
        if word not in had and (singular(word) in had or {word, singular(word)} & (_REACH - known))
    ]


def _unshared(original: str, candidate: str) -> list[str]:
    """Shared work the candidate gives to the owner alone."""
    shared = _SHARED.search(original)
    if shared is None:
        return []
    if not _SHARED.search(candidate):
        return [f"leaves out {shared.group(0)!r}, which says the work was shared"]
    helped, own = _split_work(original, _SHARED_ACTION)
    still_helped, now_own = _split_work(candidate, _SHARED, whole_clause=True, helped=helped)
    only_helped = _stems(helped) - _stems(own) - _stems(still_helped)
    taken = next((word for word in now_own if stem(word) in only_helped), None)
    if taken is None:
        return []
    return [f"says {taken!r} as your own work, where your line says it was shared"]


def _split_work(
    text: str,
    marker: re.Pattern[str],
    *,
    whole_clause: bool = False,
    helped: Sequence[str] = (),
) -> tuple[list[str], list[str]]:
    """The words of the shared work in `text`, and of the owner's own.

    Shared work runs from its marker (or from the start of the marker's clause)
    to the next clause that opens with a past-tense verb of its own: "helped
    design and build" is one piece of work, "helped design and built" is two.
    `helped` is the shared work already known, where "automated" may describe a thing.
    """
    shared: list[str] = []
    own: list[str] = []
    is_shared = False
    for clause in _CLAUSE.split(text.lower()):
        words = [word for word in _WORD.findall(clause) if word not in _LINKING]
        found = marker.search(clause)
        if found:
            before = [] if whole_clause else _WORD.findall(clause[: found.start()])
            own = [*own, *(word for word in before if word not in _LINKING)]
            words = _WORD.findall(clause if whole_clause else clause[found.end() :])
            shared = [*shared, *(word for word in words if word not in _LINKING)]
            is_shared = True
            continue
        if is_shared and _opens_its_own_work(words, [*helped, *shared]):
            is_shared = False
        shared, own = ([*shared, *words], own) if is_shared else (shared, [*own, *words])
    return shared, own


def _opens_its_own_work(words: list[str], shared: list[str]) -> bool:
    """Whether a clause after shared work starts with a verb the shared work did not use."""
    opening = next((word for word in words if not word.endswith("ly") and word != "later"), "")
    return opening not in shared and _is_past(opening)


def _stems(words: list[str]) -> frozenset[str]:
    return frozenset(stem(word) for word in words)


def _surer(original: str, candidate: str) -> list[str]:
    """Words of doubt or testing the candidate drops."""
    return [
        f"leaves out {found.group(0)!r}, which says how far the work went"
        for said, kept in _DOUBT
        if (found := re.search(rf"\b(?:{said})\b", original, re.IGNORECASE))
        and not re.search(rf"\b(?:{kept})\b", candidate, re.IGNORECASE)
    ]


def _denies_otherwise(original: str, candidate: str) -> list[str]:
    """A "not" the candidate drops, or one it adds."""
    was, now = original.lower(), candidate.lower()
    if _NOT.search(now) and not (_NOT.search(was) or _KEPT_OUT.search(was)):
        return ["says something was not done, which your line does not say"]
    # A word like "removed" says "not" another way only when it is new.
    if set(_KEPT_OUT.findall(now)) - set(_KEPT_OUT.findall(was)):
        return []
    lost = _NOT.search(was)
    if lost and not _NOT.search(now):
        return [f"leaves out {lost.group(0)!r}, which turns your line around"]
    denied = {word for found in _NOT.finditer(was) if (word := _denied_by(was, found))}
    still = {near for found in _NOT.finditer(now) for near in _after(now, found)}
    said = set(_WORD.findall(now)) - still
    for word in sorted(denied):
        if any(same_action(word, w) for w in said) and not any(same_action(word, w) for w in still):
            return [f"says {word!r} was so, where your line says it was not"]
    return []


def _denied_by(text: str, found: re.Match[str]) -> str | None:
    return next((word for word in _after(text, found) if word not in _JOINING), None)


def _after(text: str, found: re.Match[str]) -> list[str]:
    """The words a "not" can reach: the next few in its own clause."""
    near = text[found.end() : found.end() + _DENIED_CHARS]
    return _WORD.findall(_CLAUSE.split(near, maxsplit=1)[0])[:_DENIED_WITHIN]


def _done_instead(original: str, candidate: str) -> list[str]:
    """Work the candidate says was done and the line does not: "Deployed" for "Tested".

    Never backed by a linked repository: its files show a tool, not who did what.
    """
    named = frozenset(
        [
            *(word for skill in find_skills(candidate) for word in _named_by(skill, candidate)),
            *_practices_shown(original, candidate),
        ]
    )
    new = new_actions(original, candidate, named)
    if new:
        return [f"says {word!r}, which your line does not say you did" for word in new]
    moved = swapped_work(_CLAUSE.split(original), _CLAUSE.split(candidate))
    return [f"says you {moved!r} what your line says you did something else to"] if moved else []


def _second_action(original: str, candidate: str) -> list[str]:
    """A second thing done at the start of the line: "Reviewed and fixed" for "Fixed".

    `_added` reads "reviewed" and the line's "reviews" as one word.
    """
    opening = _TWO_ACTIONS.match(candidate.lower())
    if opening is None or not all(_is_past(word) for word in opening.groups()):
        return []
    joined = [frozenset(map(_plain, pair)) for pair in _TWO_WORDS.findall(original.lower())]
    if _TWO_ACTIONS.match(original.lower()) or frozenset(map(_plain, opening.groups())) in joined:
        return []
    said = _WORD.findall(original.lower())
    new = next((word for word in opening.groups() if word not in said), None)
    return [f"adds {new!r} as a second thing you did"] if new else []


def _plain(verb: str) -> str:
    return _PLAIN_FORM.get(verb, stem(verb))


def _is_past(word: str) -> bool:
    return word.endswith("ed") or word in _IRREGULAR_PAST


def _added(original: str, candidate: str, evidence: str) -> list[str]:
    """What the candidate says on top of the line, when it is more than a swap.

    A rewording trades a word for another ("cutting" for "reducing"). One that
    brings in more words than it lets go is saying something else as well:
    "ensuring system reliability", "Designed and built". A known tool is left
    to `rewrite.vet`, which asks whether the résumé backs it.
    """
    had, has = (
        content_words(as_verbs(original)),
        content_words(as_verbs(_IT_RAN.sub(" ", candidate))),
    )
    shown = [word for word in content_words(evidence) if not is_action(word)]
    backed = [*shown, *_practices_shown(original, candidate)]
    tools = {word for skill in find_skills(candidate) for word in _named_by(skill, candidate)}
    new = [
        word
        for word in has
        if word not in tools
        and not any(same_word(word, said) for said in (*had, *backed))
        and not _another_name(word, original)
    ]
    gone = [old for old in had if not any(same_word(old, w) for w in has)]
    if len(new) <= len(gone):
        return []
    return ["adds " + ", ".join(repr(w) for w in new[:_NAMED]) + ", which your line does not say"]


def content_words(text: str) -> list[str]:
    """The words of `text` that claim something, lower case, in order, once each."""
    words = dict.fromkeys(_CONTENT.findall(re.sub(r"['’]s\b", "", text.lower())))
    # Saying the work was shared claims less, never more.
    return [word for word in words if word not in _JOINING and not _SHARED.fullmatch(word)]


def _named_by(skill: Skill, text: str) -> list[str]:
    found = skill.pattern.search(text)
    return _CONTENT.findall(found.group(0).lower()) if found else []


def _practices_shown(original: str, candidate: str) -> list[str]:
    """Words of a practice the line's own tool shows: "automated testing" for pytest."""
    said = candidate.lower()
    shown = [name for name in phrases() if name in said and affirmed_in(name, original)]
    return [word for name in shown for word in name.split()]


def _another_name(word: str, text: str) -> bool:
    """Whether `word` is a second name for something `text` says: "K8s", "ETL"."""
    names = equivalents(word) - {word}
    return any(re.search(rf"\b{re.escape(name)}\b", text, re.IGNORECASE) for name in names)


def same_word(one: str, other: str) -> bool:
    """Whether two words are one word in two forms."""
    if {one, singular(one), stem(one)} & {other, singular(other), stem(other)}:
        return True
    short, long = sorted((one, other), key=len)
    return len(short) >= _ROOT and long.startswith(short[: max(_ROOT, len(short) - 1)])
