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

#: Every word a plain "are you authorized to work?" is made of.
_AUTHORIZATION_WORDS = frozenset(
    """
    a an the and or of to in for from at by with on as is are be do does will would can have has
    you your i my we our us it this that these here there which what either if
    currently current now presently today time any point moment
    legal legally lawful lawfully right eligible eligibility authorized authorised authorization
    authorisation permitted permission allowed able permit status valid
    work working worked employed employment employer employers company role position job
    location located country city united states america usa u s hired applying applied
    please describe indicate select state confirm provide specify enter
    """.split()  # noqa: SIM905
)
#: What a sponsorship question adds. "Do you need a work permit?" names no sponsorship and
#: is not "are you authorized?", so without a sponsorship word none of these is plain.
_SPONSORSHIP_WORDS = frozenset(
    """
    need needs needing require requires required requirement future later
    sponsor sponsored sponsoring sponsorship visa visas immigration support transfer extension
    h1b h 1b tn opt cpt e g etc such including example like type based case petition
    continue continuing remain obtain maintain begin start commence accept
    """.split()  # noqa: SIM905
)
#: What a form adds after its question, which is not part of it.
_FORM_NOTES = re.compile(
    r"\(?\s*\b(?:yes\s*(?:/|or)\s*no|y\s*/\s*n|required|optional)\b\s*\)?\s*$|\*"
    r"|\((?:yes\s*(?:/|or|,)\s*no|y\s*/\s*n|required|optional)\)",
    re.I,
)
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
_SPONSORSHIP = re.compile(r"\b(?:sponsor\w*|visas?|h-?1b)\b", re.I)
_BARE = re.compile(r"\s*(?:yes|no|y|n|true|false)\b", re.I)
_NOW = re.compile(r"\b(?:now|current(?:ly)?|today|presently|moment|this time)\b", re.I)
_LATER = re.compile(r"\b(?:future|later)\b", re.I)
#: Instructions that turn the answer round: "Answer Yes if you do NOT require it". Help text
#: that asks a question of its own is one too.
_INSTRUCTED = re.compile(r"\b(?:yes|no)\b.*\bif\b|\bif\b.*\b(?:yes|no)\b|\bnot\b|\?", re.I | re.S)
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
    label = _FORM_NOTES.sub(" ", question.label.strip())
    asks_sponsorship = bool(_SPONSORSHIP.search(label))
    plain = _AUTHORIZATION_WORDS | (_SPONSORSHIP_WORDS if asks_sponsorship else frozenset())
    if set(_WORD.findall(label.casefold())) - plain:
        return False
    if question.help_text and _INSTRUCTED.search(question.help_text):
        return False
    # "Now or in the future" is the stored answer's question. One of the two is not.
    is_one_sided = bool(_NOW.search(label)) != bool(_LATER.search(label))
    return not (asks_sponsorship and is_one_sided)


def fits_stored_answer(question: Question, attribute: str, value: object = None) -> bool:
    """False sends the question to the owner in the employer's own words."""
    if attribute in _SAME_HOWEVER_ASKED:
        return True
    if attribute == "salary_expectation":
        return not _OTHER_PAY_PERIOD.search(question.label)
    if attribute == "work_auth":
        # A bare "Yes" to "authorized to work?" is the wrong way round for "sponsorship?".
        if _BARE.match(str(value or "")) and _SPONSORSHIP.search(question.label):
            return False
        return _is_plain_legal_question(question)
    return not (_NEGATION.search(question.label) or _DURATION.search(question.label))
