"""Whether a reworded line claims a wider scope than the owner's own line.

One answer for every one-line change: the line editor, editorial mode and the
save that judges both again (`line_edit._judge`).
"""

from __future__ import annotations

import re

from packages.tailor.guard import singular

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
completely always
"""
_REACH = frozenset(_REACH_TEXT.split())
#: Words that say the work was shared. Losing one claims all of it.
_SHARED = re.compile(
    r"\b(?:help|assist|contribut|support|participat|collaborat|co-)\w*|\bpart of\b", re.IGNORECASE
)


def enlarges(original: str, candidate: str) -> tuple[str, ...]:
    """Each way `candidate` claims a wider scope than `original`. Empty when it does not.

    Word lists, not a reading of the sentence. A refusal costs one rewording.
    """
    had = set(_WORD.findall(original.lower()))
    known = had | {singular(word) for word in had}
    wider = [
        f"says {word!r}, which is more than your line says"
        for word in dict.fromkeys(_WORD.findall(candidate.lower()))
        if word not in had and (singular(word) in had or {word, singular(word)} & (_REACH - known))
    ]
    shared = _SHARED.search(original)
    if shared and not _SHARED.search(candidate):
        wider.append(f"leaves out {shared.group(0)!r}, which says the work was shared")
    return tuple(wider)
