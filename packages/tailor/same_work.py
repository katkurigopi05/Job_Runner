"""New words a rewrite may use because the owner's own lines already say them.

Two cases, and neither is a word list:

- **A tool another line of the same entry names for the same work.** "Used
  Matplotlib to plot the pulley readings" backs "Plotted the pulley readings
  with Matplotlib". The other line may say nothing else this line does not:
  "tested the powered gate" is another gate, and backs nothing here.
- **A short name for words the line spells out.** "Portable Document Format"
  is PDF. The letters have to come from those words, in order.

Everything else a rewrite adds is still refused (§2.1).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import replace

from packages.matching.skill_vocab import find_skills
from packages.tailor.actions import is_action, same_action
from packages.tailor.aliases import equivalents
from packages.tailor.guard import CorpusItem, GuardReport, SourceCorpus, stem
from packages.tailor.links import broken
from packages.tailor.scope import content_words, enlarges, same_word

#: How much of the line's own subject the other line has to name.
_MIN_SHARED_WORDS = 2
_MIN_SHARED_SHARE = 0.5
#: Two letters are too few to say which words they stand for.
_MIN_SHORT_NAME = 3

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9+#]*(?:[.-][A-Za-z0-9]+)*")
_SHORT_NAME = re.compile(rf"(?<![\w-])([A-Z]{{{_MIN_SHORT_NAME},}})s?(?![\w-])")
_SPELLED = re.compile(r"[A-Za-z]+")
#: Words a short name leaves out: "Department of Energy" is DOE or DE.
_LEFT_OUT = frozenset({"a", "an", "and", "for", "in", "of", "on", "or", "the", "to"})


def backed_names(original: str, candidate: str, entry_lines: Iterable[str]) -> frozenset[str]:
    """Names the candidate adds that another line of the entry gives to this same work."""
    had = content_words(original)
    new = [
        word for word in content_words(candidate) if not any(same_word(word, own) for own in had)
    ]
    names = frozenset(new) & _written_as_names(candidate)
    if not names:
        return frozenset()
    subject = [word for word in had if not is_action(word)]
    backed: set[str] = set()
    for line in entry_lines:
        words = content_words(line)
        said = names.intersection(words)
        if said and _is_same_work(original, subject, [w for w in words if w not in said]):
            backed |= said
    return frozenset(backed)


def _written_as_names(text: str) -> frozenset[str]:
    """Lower-case words `text` writes as a name: a capital past its first word, or a known skill."""
    words = list(_NAME.finditer(text))
    capital = {w.group(0).lower() for w in words[1:] if any(c.isupper() for c in w.group(0))}
    known = {
        word.lower()
        for skill in find_skills(text)
        if (found := skill.pattern.search(text))
        for word in _NAME.findall(found.group(0))
    }
    return frozenset(capital | known)


def _same(one: str, other: str) -> bool:
    """`scope.same_word`, and "trimmed" for "trim": a doubled last letter is only spelling."""
    return same_word(one, other) or _root(one) == _root(other)


def _root(word: str) -> str:
    root = stem(word)
    return root[:-1] if len(root) > _MIN_SHORT_NAME and root[-1] == root[-2] else root


def _is_same_work(original: str, subject: Sequence[str], other: Sequence[str]) -> bool:
    """Whether `other`, a line's words without the names, is about `original` and nothing more."""
    things = [word for word in other if not is_action(word)]
    said = content_words(original)
    if any(not any(_same(thing, own) for own in said) for thing in things):
        return False
    shared = [own for own in subject if any(_same(thing, own) for thing in things)]
    if len(shared) < _MIN_SHARED_WORDS or len(shared) < _MIN_SHARED_SHARE * len(subject):
        return False
    done = [word for word in _SPELLED.findall(original.lower()) if is_action(word)][:1]
    others = [word for word in other if is_action(word)]
    return not others or any(
        same_action(one, two) or _same(one, two) for one in done for two in others
    )


def shortened(original: str, candidate: str) -> tuple[str, frozenset[str]]:
    """`original` with the words `candidate` shortens written short, and those short names.

    Read this way, a rewrite that says PDF for "Portable Document Format"
    drops nothing and adds nothing. A short name that already means something
    else is not taken: "annual inventory" is not AI, and "sample quality log"
    is not SQL. Nor is one whose words the candidate still has.
    """
    found: set[str] = set()
    for short in dict.fromkeys(_SHORT_NAME.findall(candidate)):
        if equivalents(short) or any(find_skills(short)):
            continue
        span = _spelled_out(short.lower(), original)
        if span is None or original[slice(*span)].lower() in candidate.lower():
            continue
        original = original[: span[0]] + short + original[span[1] :]
        found.add(short.lower())
    return original, frozenset(found)


def _spelled_out(short: str, text: str) -> tuple[int, int] | None:
    """Where `text` spells `short` out: words in a row whose first letters are `short`.

    The last word may give more than its first: "radio-frequency
    identification" is RFID.
    """
    words = [w for w in _SPELLED.finditer(text) if w.group(0).lower() not in _LEFT_OUT]
    for start in range(len(words)):
        left = short
        for used, word in enumerate(words[start:], start=1):
            said = word.group(0).lower()
            if used > 1 and said.startswith(left):
                return words[start].start(), word.end()
            if said[0] != left[0] or len(left) == 1:
                break
            left = left[1:]
    return None


def entry_lines(corpus: SourceCorpus, scope: CorpusItem | None) -> tuple[str, ...]:
    """The lines of the entry `scope` is part of. A corpus with no entries is one entry."""
    if scope is None:
        return () if corpus.items else tuple(corpus.text.splitlines())
    texts = [scope.text]
    if scope.entry:
        texts += [
            item.text
            for item in corpus.items
            if item is not scope and (item.section, item.entry) == (scope.section, scope.entry)
        ]
    return tuple(line for text in texts for line in text.splitlines())


def claims_more(
    original: str, candidate: str, corpus: SourceCorpus, scope: CorpusItem | None
) -> tuple[str, ...]:
    """`scope.enlarges`, once the owner's own lines have had their say, and `links.broken`."""
    short_line, _ = shortened(original, candidate)
    linked = scope.usable_evidence_text if scope else ""
    lines = entry_lines(corpus, scope)
    names = backed_names(original, candidate, lines)
    return (
        *enlarges(short_line, candidate, " ".join([linked, *sorted(names)]).strip()),
        *broken(short_line, candidate, lines, names),
    )


def without(report: GuardReport, names: frozenset[str]) -> GuardReport:
    """`report` without its complaints about `names`."""
    if not names or report.ok:
        return report
    left = [v for v in report.violations if v.entity.normalized not in names]
    return replace(report, ok=not left, violations=left)
