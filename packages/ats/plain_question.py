"""Whether a stored answer fits the way an employer asked.

One work-authorization answer is stored, and employers ask for it both ways round:
"authorized to work?", "unable to work legally?", "exempt from needing a visa?". No
list of negative words is ever complete, so this works the other way: the question
has to be made only of words known to be plain. One unknown word, and the owner
answers it with the employer's wording in front of them (CLAUDE.md §2.2, §2.4).
"""

from __future__ import annotations

import re

from packages.ats.base import Question

#: Every word a plain work-authorization or sponsorship question is made of.
_PLAIN_WORDS = """
    a an the and or of to in for from at by with on as is are be do does will would can have has
    you your i my we our us it this that these here there which where what when either
    currently current now presently today future later time any point moment
    legal legally lawful lawfully right eligible eligibility authorized authorised authorization
    authorisation permitted permission allowed able permit status valid
    work working worked employed employment employer employers company role position job
    location located country united states america usa u s
    need needs needing require requires required requirement sponsor sponsored sponsoring
    sponsorship visa visas immigration support transfer extension h1b h 1b e g etc such
    including example like related type kind hold
    continue continuing remain obtain maintain begin start accept
    please describe indicate select state confirm provide specify enter
"""
_PLAIN = frozenset(_PLAIN_WORDS.split())
#: What a form adds after its question, which is not part of it.
_FORM_NOTES = re.compile(
    r"\(?\s*\b(?:yes\s*(?:/|or|,)\s*no|y\s*/\s*n|required|optional)\b\s*\)?|\*", re.I
)
_SPONSORSHIP = re.compile(r"\b(?:sponsor\w*|visas?|h-?1b)\b", re.I)
_NOW = re.compile(r"\b(?:now|current(?:ly)?|today|presently|moment)\b", re.I)
_LATER = re.compile(r"\b(?:future|later)\b", re.I)
#: Instructions that turn the answer round: "Answer Yes if you do NOT require it".
_INSTRUCTED = re.compile(r"\b(?:yes|no)\b.*\bif\b|\bif\b.*\b(?:yes|no)\b|\bnot\b", re.I | re.S)
#: One yearly figure is stored.
_OTHER_PAY_PERIOD = re.compile(
    r"\b(?:hourly|monthly|weekly|daily)\b|(?:\bper|\ban?|/)\s*(?:hour|hr|month|week|day)\b", re.I
)
_NEGATION = re.compile(r"\b(?:not|no|never|without|unable|other than)\b|n['’]t\b", re.I)
_DURATION = re.compile(
    r"\b(?:how many|number of|at least|fewer than|less than|more than)\b.*\b(?:years?|months?)\b"
    r"|\b\d+(?:\.\d+)?[\s-]*(?:years?|months?)\b",
    re.I,
)
#: One value however the label words it: "Phone no.", "City, State (do not abbreviate)".
_SAME_HOWEVER_ASKED = frozenset(
    {
        "first_name",
        "last_name",
        "full_name",
        "email",
        "phone",
        "linkedin",
        "github",
        "portfolio",
        "resume",
        "cover_letter",
        "location",
    }
)


def _is_plain_legal_question(question: Question) -> bool:
    label = _FORM_NOTES.sub(" ", question.label.casefold())
    if set(re.findall(r"[a-z0-9'’]+", label)) - _PLAIN:
        return False
    if question.help_text and _INSTRUCTED.search(question.help_text):
        return False
    # "Now or in the future" is the stored answer's question. One of the two is not.
    one_sided = bool(_NOW.search(label)) != bool(_LATER.search(label))
    return not (_SPONSORSHIP.search(label) and one_sided)


def fits_stored_answer(question: Question, attribute: str, value: object = None) -> bool:
    """False sends the question to the owner in the employer's own words."""
    if attribute in _SAME_HOWEVER_ASKED:
        return True
    if attribute == "salary_expectation":
        return not _OTHER_PAY_PERIOD.search(question.label)
    if attribute == "work_auth":
        # A bare "Yes" to "authorized to work?" is the wrong way round for "sponsorship?".
        is_bare = str(value or "").strip().casefold() in {"yes", "no"}
        if is_bare and _SPONSORSHIP.search(question.label):
            return False
        return _is_plain_legal_question(question)
    return not (_NEGATION.search(question.label) or _DURATION.search(question.label))
