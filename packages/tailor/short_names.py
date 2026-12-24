"""A name a rewrite writes as initials: "PDF" for "Portable Document Format".

The guard reads that as three words dropped and one added. Initials alone are
no proof, because "GPU" is also "general purpose user" (review 296), so
nothing is accepted here. The rewrite is spelled out again for the checks to
read, and `second_opinion.py` asks whether the short name means the same.
"""

from __future__ import annotations

import re

from packages.matching.skill_vocab import find_skills
from packages.tailor.aliases import equivalents

#: Two letters are too few to say which words they stand for.
_MIN_LETTERS = 3
_SHORT_NAME = re.compile(rf"(?<![\w-])[A-Z]{{{_MIN_LETTERS},}}(?![\w-])")
_WORD = re.compile(r"[A-Za-z]+")
#: Words a short name leaves out: "Department of Energy" is DOE or DE.
_LEFT_OUT = frozenset({"a", "an", "and", "for", "in", "of", "on", "or", "the", "to"})


def spelled_out(line: str, candidate: str) -> str:
    """`candidate` with each short name written as the words of `line` it stands for.

    One that already names a tool is left as it is: "sample quality log" is
    not SQL. So is one whose words the candidate still has.
    """

    def words_for(match: re.Match[str]) -> str:
        short = match.group(0)
        if equivalents(short) or any(find_skills(short)):
            return short
        words = _spelling(short.lower(), line)
        return short if words is None or words.lower() in candidate.lower() else words

    return _SHORT_NAME.sub(words_for, candidate)


def _spelling(short: str, line: str) -> str | None:
    """The words in a row of `line` whose first letters are `short`.

    The last word may give more than its first: "radio-frequency
    identification" is RFID.
    """
    words = [w for w in _WORD.finditer(line) if w.group(0).lower() not in _LEFT_OUT]
    for start in range(len(words)):
        left = short
        for used, word in enumerate(words[start:], start=1):
            said = word.group(0).lower()
            if used > 1 and said.startswith(left):
                return line[words[start].start() : word.end()]
            if said[0] != left[0] or len(left) == 1:
                break
            left = left[1:]
    return None
