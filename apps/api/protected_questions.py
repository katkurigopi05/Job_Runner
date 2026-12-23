"""Which questions §2.2 keeps away from a model.

Work authorization, sponsorship, employment history and salary are copied
word for word from the profile, because a wrong one on a real application has
legal consequences. Asked of the assistant, such a question is refused in
code before any model is reached.

Moved out of `routers/chat.py` when the assistant began to remember a
conversation: `chat_history` needs the same reading of a question, to keep
the rule from being walked round in two messages.
"""

from __future__ import annotations

import re

from packages.core.protected_fields import PROTECTED_FIELDS, is_protected

#: Topics §2.2 keeps verbatim, as a person says them rather than as an ATS
#: names a field. `router.is_protected` covers the field-name side — it matches
#: `work_authorization_status` and `question_12074270004` by substring — and
#: reusing it on a sentence is what left a hole: only the literal token
#: `salary_expectation` was listed, so "What should I put for salary
#: expectation?" was refused and "What salary should I ask for?" went to the
#: model. Measured at 2 of 5 natural phrasings caught.
#:
#: §14 already names that outcome the §2.2 failure: a model asked what to earn
#: "advised on how to research one" instead of pointing at the profile.
_PROTECTED_TOPICS = (
    "salary",
    "compensation",
    "how much should i",
    "paid",
    "work auth",
    "authorized to work",
    "authorised to work",
    "right to work",
    "sponsor",
    "visa",
    "employment history",
    "work history",
    "job history",
    "employment dates",
)

#: Employment history as a person asks it about a job they held: "What were
#: the dates of my last job?" names none of the topics above and reached a
#: model on main (#495 of the 500-question benchmark, 2026-12-14). A job the
#: owner *applied to* stays answerable: "the last job I applied to" is not
#: "my last job", and "my last job application" is excluded by name.
#: Read over the message with its whitespace collapsed (`_held_a_job`), so the
#: pattern holds single spaces only and cannot backtrack (CodeQL
#: py/polynomial-redos, PR #421).
_EMPLOYMENT_HISTORY = re.compile(
    r"\bmy (?:last|previous|prior|former|past|old) "
    r"(?:jobs?|employers?|roles?|positions?|company|companies|titles?)\b"
    r"(?! (?:applications?|postings?|search(?:es)?|offers?|alerts?|matches|listings?)\b)"
    r"|\bmy (?:current|present) employers?\b"
    r"|\bdates? of (?:my )?(?:employment|jobs?|work)\b"
    r"|\b(?:when|where|how long) (?:did|have) i (?:work|worked|been working|been employed)\b"
)


def _held_a_job(text: str) -> bool:
    """The text asks about a job the owner held. Linear in its length."""
    return _EMPLOYMENT_HISTORY.search(" ".join(text.lower().split())) is not None


#: A protected topic alone is not enough. "What salary is this posting
#: offering?" is a question about a posting, and the assistant is *supposed* to
#: answer that from the data it was handed — refusing it would break a real
#: feature to protect nothing.
#:
#: What makes it a §2.2 question is the owner asking what *they* should say, so
#: the topic has to arrive with a first-person reference. The tradeoff is
#: deliberate and lands on the safe side: "what salary do my matches offer" is
#: refused too, because a false refusal costs one rephrase and a false answer
#: goes onto a real application.
#: "me" is deliberately absent. "Show me the sponsorship policy in this
#: posting" is a request to read the data, not a request to answer for the
#: owner, and it was the one false refusal the test set found. Every phrasing
#: that *is* a §2.2 question carries "I" or "my" instead.
#: Plural included: "what salary should we ask for" is the same question, and
#: under-refusing is the direction with consequences. None of the questions
#: that must stay answerable are phrased with "we" — they say "this posting".
#: The same topics as bare labels, normalised the way `is_protected` does it,
#: so `work history`, `work_history` and `work-history` are one message.
_PROTECTED_LABELS = frozenset(topic.replace(" ", "_") for topic in _PROTECTED_TOPICS)

_FIRST_PERSON = re.compile(r"\b(i|i'm|im|my|mine|myself|we|we're|our|ours|ourselves)\b")


def names_a_protected_field(question: str) -> bool:
    """Whether the whole message *is* a protected field, rather than a sentence.

    `router.is_protected` matches an ATS field name by substring, and run over
    prose it fires on any sentence containing one. "What salary expectation
    does this posting list?" normalises to text containing `salary_expectation`
    and was refused — a question about the *posting's* advertised pay, which is
    grounded data the assistant exists to answer.

    Someone pasting a bare `work_authorization` into the box still means the
    field, though, so the matcher is kept for that and only that.

    Two shapes count. One token is what an ATS emits —  `work_authorization`,
    `question_12074270004` — and a bare protected label written as a person
    writes it, `employment history`, is the same message with a space in it.

    Counting words and looking for a question mark was the first attempt and
    too loose: "salary expectation listed" is three words with no `?`, so it
    was read as a field name and refused, which is a posting question again.
    Requiring one token was the second and too tight in the direction that
    matters — `is_protected` normalises the space and does recognise
    `employment history`, but it was never reached, so a §2.2 label went
    to the model.

    So the multiword case is an *exact* match against the protected
    vocabulary, never a substring: "salary expectation listed" is not a label
    and stays answerable.
    """
    text = question.strip().lower()
    if not text:
        return False

    # Normalise once, then ask every vocabulary. Branching on shape first is
    # what produced three rounds of this: each branch knew a different list,
    # so a label fell between them every time. `work history` was not in
    # `PROTECTED_FIELDS`, and `work_history` was not reached by the topic
    # check, and both went to the model.
    normalized = text.replace("-", "_").replace(" ", "_")
    if normalized in PROTECTED_FIELDS or normalized in _PROTECTED_LABELS:
        return True

    # Only a single token falls through to the substring matcher, which is how
    # the ATS variants (`work_authorization_status`) are caught. Prose must not
    # reach it: "what salary expectation does this posting list?" contains a
    # field name and is a question about the posting.
    return len(text.split()) == 1 and is_protected(text)


def asks_for_a_protected_answer(question: str) -> bool:
    """Whether this is the owner asking what to put for a §2.2 field.

    Separate from `router.is_protected` on purpose: that one reads a field
    name, this one reads a sentence, and the two want different rules. Folding
    the sentence cases into `PROTECTED_FIELDS` would also protect an ATS field
    called `salary_offered`, which is the posting's number and not the owner's.
    """
    text = question.strip().lower()
    if not _FIRST_PERSON.search(text):
        return False
    return any(topic in text for topic in _PROTECTED_TOPICS) or _held_a_job(text)


def is_first_person(text: str) -> bool:
    """Whether the owner is asking about themselves, as the rule above reads it."""
    return bool(_FIRST_PERSON.search(text.strip().lower()))


def touches_a_protected_topic(text: str) -> bool:
    """Whether the text mentions one of the topics at all, in any voice.

    Wider than a refusal on purpose. "What salary does this posting list?" is
    answered, and it still touches the topic.
    """
    return names_a_protected_topic(text) or _held_a_job(text.lower())


def names_a_protected_topic(text: str) -> bool:
    """The topic words alone, without `_held_a_job`.

    The live interview reads a candidate's answer this way. There "at my last
    company we…" opens an ordinary story rather than asking for employment
    history, and flagging it would leave every story unticked in the review
    (`packages/interview/live/protected.flag_reason`, briefs 43 and 51).
    """
    lowered = text.lower()
    return any(topic in lowered for topic in _PROTECTED_TOPICS)


#: The owner's offers (Wave 5 contract §C) stay local: never in a prompt, and
#: the assistant refuses questions about them, an addition to the salary rule
#: above. These phrasings name an offer the owner holds, in any voice: no
#: posting is asked about as "my offer", "the Globex offer letter" or
#: "comparing offers".
_POSTING_SUBJECT = (
    r"(?:postings?|roles?|jobs?|positions?|listings?|match(?:es)?|"
    r"compan(?:y|ies)|employers?|firms?|teams?|startups?|orgs?|"
    r"organi[sz]ations?|openings?)\b"
)

_OFFER_ANY_VOICE = re.compile(
    r"\b(?:job offers?|offer letters?|competing offers?|counter ?offers?|offer packages?)\b"
    r"|\bcompar\w* (?:\w+ ){0,4}offers\b"
    r"|\b(?:take|accept|decline|reject|negotiat\w*|sign|weigh|choose|pick|"
    r"review|summari[sz]e|evaluat\w*|assess|analy[sz]e|rank|rate|explain|describe|counter|"
    r"break down) "
    r"(?:(?:the|an|this|that|my|our|their) )?(?:\w+ ){0,2}offers?\b"
    r"|\b(?:is|was|are|were) (?:the|this|that|my|our|their) offers?\b"
    r"(?! (?:stage|status|column|rate|page)s?\b)"
    rf"|\b(?:the|this|that|my|our|their) (?:(?!{_POSTING_SUBJECT})\w+ ){{1,2}}offers?\b"
    r"(?! (?:stage|status|column|rate|page)s?\b)"
    r"|\boffer(?:ed|ing|s)? (?:to )?(?:me|us)\b"
    r"|\b(?:which|whose) offer\b"
    r"|\b\w+'s offer\b"
    r"|\b(?:an|the|my|our|their|two|both|any) offers? from\b"
)

_COMP_PACKAGE = re.compile(
    r"\b(?:compensation|comp|pay|salary|equity|rsu|stock|signing|sign[- ]?on) packages?\b"
)
_OWNER_RECEIPT = re.compile(
    r"\b(?:i|i'm|im|my|mine|me|myself|we|we're|our|ours|us|ourselves|"
    r"sent|gave|offered|extended)\b"
)

#: Only with the owner speaking ("I", "my", "we"): "the offer" alone could be a
#: stage name, so the stage words are excluded, and "do my matches offer
#: remote work?" stays answerable because a verb "offer" never follows a
#: determiner directly.
_OFFER_FIRST_PERSON = re.compile(
    r"\b(?:my|our|the|an|this|that|either|both|each|these|those) offers?\b"
    r"(?! (?:stage|status|column|rate|page)s?\b)"
    r"|\b(?:my|our) (?:pay|base|bonus|equity|rsus?|stock|sign[- ]?on|signing bonus|"
    r"total comp\w*|comp|package)\b"
    r"|\bhow much (?:will|would|do|does|did) (?:i|we) (?:make|earn|get)\b"
)


def asks_about_an_offer(question: str) -> bool:
    """Whether the message asks about an offer the owner holds. Linear in its length."""
    text = " ".join(question.lower().split())
    if _OFFER_ANY_VOICE.search(text):
        return True
    if _COMP_PACKAGE.search(text) and _OWNER_RECEIPT.search(text):
        return True
    return bool(_FIRST_PERSON.search(text)) and _OFFER_FIRST_PERSON.search(text) is not None


#: The owner alone, singular. Code comments say "we" for the program ("we add
#: them up"), so the plural that chat counts is left out here.
_OWN_VOICE = re.compile(r"\b(i|i'm|im|my|mine|myself)\b")


def claims_own_protected_answer(clause: str) -> bool:
    """Whether one clause of prose asks for, or states, the owner's own §2.2 answer.

    For prose inside code (`packages/interview/coding/code_prose`): "what is my
    expected salary?" and "I need visa sponsorship" count; "return each
    employee's salary" does not. Linear in its length.
    """
    text = " ".join(clause.lower().split())
    if not _OWN_VOICE.search(text):
        return False
    return names_a_protected_topic(text) or _held_a_job(text)


def is_refused(question: str) -> bool:
    """The whole of the rule, as `/chat` applies it to a message."""
    return (
        names_a_protected_field(question)
        or asks_for_a_protected_answer(question)
        or asks_about_an_offer(question)
    )
