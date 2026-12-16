"""What a live interview keeps off the network, and what Kaggle's reply may be.

Both checks run in code around the one remote call the live interview makes,
the follow-up's wording (`engine.remote_followup`), and both fail closed: a
case they refuse is asked by the local template.

- `stays_local` runs before any provider is built. It is the lead's reading of
  §2.2 for a mock interview (brief 43, decided 2026-12-15). An answer stating
  eligibility or pay is always local. Employment history is local when the
  question asks for it, or when the answer is mainly employers with dates. An
  ordinary story that mentions one employer is not, or no follow-up would ever
  be remote. The shared matcher (`apps/api/protected_questions.py`) supplies
  the topic words. The interview's own patterns sit here beside it.
- `allowed_followup` validates the reply positively: one sentence that opens
  with an interrogative and ends with its only question mark, with no premise
  about the candidate, no praise and no protected topic.

Moved out of `engine.py`, which re-exports the three public names.
"""

from __future__ import annotations

import re

from apps.api.protected_questions import names_a_protected_topic, touches_a_protected_topic
from packages.interview.live.contracts import InterviewType

#: The longest follow-up from Kaggle that is spoken, in words and in characters.
MAX_FOLLOWUP_WORDS = 30
MAX_FOLLOWUP_CHARS = 200

# --------------------------------------------------------------------------
# What §2.2 keeps local in a mock interview (the lead's reading, brief 43)
# --------------------------------------------------------------------------

#: An amount of money, which the shared matcher reads only by its words:
#: "$145,000" and "160k" say salary without saying it.
_MONEY = re.compile(
    r"[$€£₹]\s?\d|\b\d+(?:[.,]\d+)?\s?k\b|\b(?:usd|dollars?|euros?|pounds|rupees|lakhs?)\b",
    re.I,
)
#: Eligibility as a candidate states it, beyond the shared topic words ("visa",
#: "sponsor", "authorized to work"): citizenship, residency, a visa by its type.
_ELIGIBILITY = re.compile(
    r"\bcitizen(?:ship)?\b|\bgreen card\b|\bpermanent resid\w*|\bresidency\b"
    r"|\bnaturali[sz]ed\b|\bimmigration\b|\bwork permit\b"
    r"|\b(?:h-?1b|h-?4|f-?1|j-?1|l-?1|o-?1|e-?3|tn|ead|cpt|(?:stem )?opt)\b"
    r"|\b(?:eligible|allowed|permitted|cleared) to work\b",
    re.I,
)
#: Pay as a candidate states it, beyond "salary", "compensation" and "paid".
_PAY = re.compile(
    r"\b(?:hourly|daily|day|my|bill(?:ing)?|contract) rate\b"
    r"|\b(?:base|current|expected|my|take-home|annual|hourly) pay\b"
    r"|\bpay (?:range|band|expectations?|rise|raise|cut|grade)\b"
    r"|\b(?:wages?|stipend|bonus(?:es)?|rsus?|stock options|ctc|per annum|lpa)\b"
    r"|\b(?:earn|earning|making) (?:about |around |roughly |over |under )?(?:\$|\d)",
    re.I,
)
#: A question asking for employment history: the résumé walk-through, leaving, gaps, dates.
_ASKS_FOR_HISTORY = re.compile(
    r"\bwalk me through your (?:r[eé]sum[eé]|cv|career|background|work history|employment)\b"
    r"|\bwhy (?:did|would) you (?:leave|quit)\b|\bwhy are you (?:leaving|looking)\b"
    r"|\bgaps? (?:in|between) (?:your )?(?:r[eé]sum[eé]|cv|employment|career|work|jobs|roles)\b"
    r"|\bdates? of (?:your )?employment\b"
    r"|\bhow long (?:were|have) you (?:been )?(?:at|with|employed)\b"
    r"|\bwhen did you (?:leave|join|start at)\b",
    re.I,
)
#: An answer's sentence about holding a job, read with a year beside it.
_EMPLOYED = re.compile(
    r"\b(?:work(?:ed|ing)?|interned) (?:at|for)\b|\bjoined\b|\bleft\b|\bemployed\b|\bhired\b"
    r"|\b(?:was|were|been|am|i'm) (?:at|with)\b|\bstarted at\b|\bmoved to\b"
    r"|\bmy (?:time|tenure|years?) (?:at|with)\b",
    re.I,
)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_SENTENCES = re.compile(r"(?<=[.!?;])\s+")


def stays_local(interview_type: InterviewType, question: str, answer: str) -> bool:
    """Whether §2.2 keeps this follow-up off the network, before any provider is built.

    Salary practice always. Otherwise: a question touching pay, eligibility or
    employment history, or asking for that history; or an answer stating
    eligibility or pay, or one that is mainly employers with dates. An ordinary
    story that mentions an employer ("at my last company we…") may be sent.
    """
    if interview_type == "salary_negotiation":
        return True
    return _protected_question(question) or _protected_answer(answer)


def _states_eligibility_or_pay(text: str) -> bool:
    return any(pattern.search(text) for pattern in (_ELIGIBILITY, _PAY, _MONEY))


def _protected_question(text: str) -> bool:
    """An interviewer's question, ours or Kaggle's, that touches §2.2."""
    return (
        touches_a_protected_topic(text)
        or _states_eligibility_or_pay(text)
        or _ASKS_FOR_HISTORY.search(text) is not None
    )


def _protected_answer(text: str) -> bool:
    return (
        names_a_protected_topic(text)
        or _states_eligibility_or_pay(text)
        or _mainly_employers_with_dates(text)
    )


def _mainly_employers_with_dates(text: str) -> bool:
    """Two sentences, or at least half of them, say where the candidate worked and when."""
    sentences = [part for part in _SENTENCES.split(text) if part.strip()]
    dated = sum(1 for part in sentences if _YEAR.search(part) and _EMPLOYED.search(part))
    return dated >= 2 or (dated > 0 and 2 * dated >= len(sentences))


#: Question keys whose text holds the owner's own material: a project's name, a saved plan.
_PRIVATE_SOURCES = ("plan:", "project:")


def shareable_question(question_key: str) -> bool:
    """A question the disclosure covers: the bank's wording or a résumé section heading."""
    return not question_key.startswith(_PRIVATE_SOURCES)


# --------------------------------------------------------------------------
# What Kaggle's reply may be: one genuine interviewer question (brief 43)
# --------------------------------------------------------------------------

#: The words a spoken follow-up opens with. Anything before them is a clause the
#: model added: feedback ("Nice work, what…"), a claim ("You led it, what…").
_OPENER = re.compile(
    r"^(?:what|how|why|when|where|which|who|whose|tell me|walk me through"
    r"|(?:can|could|would) you)\b",
    re.I,
)
#: "you" followed by a statement verb: a premise about the candidate. Preceded
#: by an auxiliary ("would you have", "did you build") it is the question itself.
_CLAIM = re.compile(
    r"\b(\w+\s+)?you(?:'re|'ve| are| have| were| had| hold| need| qualify| own| said"
    r"| told| led| built| made| ran| wrote| took| did| \w+ed)\b",
    re.I,
)
_PREMISE = re.compile(r"\b(?:since|as|because|given(?: that)?|now that) you\b", re.I)
_AUXILIARY_WORDS = (
    "would could should did do does can will might may must have has had were are was is shall"
)
_AUXILIARIES = frozenset(_AUXILIARY_WORDS.split())
_PRAISE = re.compile(
    r"\b(?:great|nice|good job|well done|impressive|excellent|awesome|amazing|fantastic"
    r"|brilliant|wonderful|thanks|thank you|glad|congrat\w*)\b",
    re.I,
)
_SENTENCE_BREAK = re.compile(r"[.!;:]\s")


def _claims_about_the_candidate(text: str) -> bool:
    if _PREMISE.search(text):
        return True
    for match in _CLAIM.finditer(text):
        before = (match.group(1) or "").strip().lower()
        if before not in _AUXILIARIES:
            return True
    return False


def allowed_followup(text: str) -> bool:
    """One genuine interviewer question, validated positively.

    A single sentence that opens with an interrogative and ends with its only
    question mark, at most MAX_FOLLOWUP_WORDS words, with no premise about the
    candidate, no praise and no §2.2 topic. Anything else is refused, and the
    local template asks.
    """
    line = " ".join(text.split())
    if not 0 < len(line) <= MAX_FOLLOWUP_CHARS or len(line.split()) > MAX_FOLLOWUP_WORDS:
        return False
    if not _OPENER.match(line):
        return False
    if not line.endswith("?") or line.count("?") != 1 or _SENTENCE_BREAK.search(line):
        return False
    if _claims_about_the_candidate(line) or _PRAISE.search(line):
        return False
    return not _protected_question(line)
