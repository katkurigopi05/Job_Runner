"""A rewrite keeps the capitals of the line it rewrites.

Qwen4 copied a posting's capitals into the middle of a line: "incident Data",
"sensitivity Analysis" (2026-12-23). The résumé's own spelling wins.
"""

from __future__ import annotations

import re

from packages.matching.skill_vocab import SKILLS, find_skills

#: One word. `Node.js` and `example.com` are one; `ci/cd` and `event-driven` two.
_WORD_RE = re.compile(r"\w+(?:\.\w+)*[+#]*")

#: What stands before a word that may open with a capital: the start of the
#: text or a line, or the end of a sentence or a colon. Marks may come between.
_OPENING_RE = re.compile(r"(?:^|\n|[.!?][\"'”’)\]]*\s|:)[\s\"'“‘(\[*•-]*$")

#: Each skill's spellings with their case kept, so "machine learning" is the
#: vocabulary's own and "Machine Learning" is not.
_SPELLINGS = {skill.key: re.compile(skill.pattern.pattern) for skill in SKILLS}

#: "Go" and "Spring" are matched only in a list, to keep verbs and seasons out
#: of a posting's skills. Here the name alone is enough.
_NAMES = frozenset(skill.label for skill in SKILLS if " " not in skill.label)


def keep_own_capitals(answer: str, original: str) -> str:
    """`answer`, with each word `original` writes only in lower case put back so.

    The first word of a sentence, a word after a colon, a word new to the line
    and a known skill's own spelling stay as answered.
    """
    written = set(_WORD_RE.findall(original))
    lower_only = {word for word in written if word == word.lower()} - {
        word.lower() for word in written if word != word.lower()
    }
    skills = [
        match.span()
        for skill in find_skills(answer)
        for match in _SPELLINGS[skill.key].finditer(answer)
    ]

    def own(match: re.Match[str]) -> str:
        word = match.group()
        lowered = word.lower()
        if word == lowered or lowered not in lower_only or word in _NAMES:
            return word
        if any(start <= match.start() and match.end() <= end for start, end in skills):
            return word
        return word if _OPENING_RE.search(answer[: match.start()]) else lowered

    return _WORD_RE.sub(own, answer)
