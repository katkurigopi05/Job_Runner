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
#: "sponsor", "authorized to work"). Read as families, not phrases (brief 46): a
#: false "local" costs a template follow-up, a false "sent" breaks §2.2. So "a …
#: national" also keeps "a national bank" local.
_ELIGIBILITY = re.compile(
    r"\bcitizen(?:ship|s)?\b|\bnationality\b|\bnational of\b|\b(?:a|an) (?:[a-z.]+ )?nationals?\b"
    r"|\b(?:green|blue|pr) card\b|\bpermanent resid\w*|\bresiden(?:cy|ce permit)\b"
    r"|\bsettled status\b|\bleave to remain\b|\bilr\b|\bnaturali[sz]\w*|\bimmigra\w*"
    r"|\bwork (?:permit|visa|status)\b|\b(?:immigration|visa|legal|residency|employment) status\b"
    r"|\b(?:h-?1-?b|h-?4|f-?1|j-?1|l-?1|o-?1|e-?3|tn|ead|cpt|(?:stem[\s-])?opt)\b"
    r"|\blegally\b|\b(?:allowed|permitted|eligible|authori[sz]ed|entitled|cleared) to work\b"
    r"|\bable to work (?:in|legally|without|here|anywhere|for any)\b",
    re.I,
)
_NUMBER_WORD = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen"
    r"|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy"
    r"|eighty|ninety|hundred|thousand|million|lakhs?|crores?)"
)
#: A figure or a figure in words: "180,000", "one hundred eighty", "one-eighty".
_AMOUNT = rf"(?:\$\s?)?(?:\d[\d,.]*|{_NUMBER_WORD}(?:[\s-]+(?:and[\s-]+)?{_NUMBER_WORD})*)"
_HEDGE = r"(?:(?:about|around|roughly|over|under|nearly|almost|close to|like|just|maybe)\s+)?"
_PAY_UNIT = (
    r"(?:k\b|grand\b|thousand\b|lakhs?\b|crores?\b"
    r"|(?:a|an|per)\s+(?:year|yr|hour|hr|month|week|day|annum)\b"
    r"|annually\b|hourly\b|yearly\b|monthly\b)"
)
#: Pay as a candidate states it, beyond "salary", "compensation" and "paid". Earn
#: or paid with a figure is pay; make or get with a figure is pay when a unit
#: follows ("a year", "grand", "k") or the figure is that large, so "I made 3
#: changes" stays a story.
_PAY = re.compile(
    r"\bcomp\b|\b(?:hourly|daily|day|my|bill(?:ing)?|contract) rate\b"
    r"|\b(?:base|current|expected|my|take-home|annual|hourly) pay\b"
    r"|\bpay (?:range|band|expectations?|rise|raise|cut|grade|is|was)\b"
    r"|\b(?:wages?|stipend|bonus(?:es)?|rsus?|stock options|ctc|per annum|lpa)\b"
    rf"|\b(?:earn(?:s|ed|ing)?|paid|pays? me)\s+{_HEDGE}{_AMOUNT}"
    r"|\b(?:make|makes|making|made|get|gets|getting|got|bring in|take home|clear)\s+"
    rf"{_HEDGE}{_AMOUNT}\s*{_PAY_UNIT}"
    r"|\b(?:make|makes|making|get|gets|getting|bring in|take home)\s+"
    rf"{_HEDGE}(?:\$\s?)?(?:\d{{1,3}}(?:,\d{{3}})+|\d{{5,}})"
    rf"|{_AMOUNT}\s*grand\b|\b\d[\d,.]*\s+(?:a|an|per)\s+(?:year|hour|annum|month)\b",
    re.I,
)
#: A question asking for employment history: the résumé walk-through, leaving,
#: gaps, dates, titles, where and how long the candidate worked.
_ASKS_FOR_HISTORY = re.compile(
    r"\bwalk me through your (?:r[eé]sum[eé]|cv|career|background|work history|employment"
    r"|(?:work )?experience|jobs|roles)\b"
    r"|\bwhy (?:did|would) you (?:leave|quit)\b|\bwhy are you (?:leaving|looking)\b"
    r"|\bgaps? (?:in|between) (?:your )?(?:r[eé]sum[eé]|cv|employment|career|work|jobs|roles)\b"
    r"|\bdates? of (?:your )?employment\b|\bwhat dates?\b|\bdates? (?:did|were) you\b"
    r"|\bhow long (?:were|have|did) you (?:been )?(?:at|with|employed|work|stay|spend)\b"
    r"|\bwhen did you (?:leave|join|start at|work)\b"
    r"|\bwhere (?:have|did|else have) you (?:worked|work|been employed)\b"
    r"|\b(?:list|name) (?:all )?your (?:previous |past |prior |former |last |old )?"
    r"(?:employers|jobs|roles|companies|positions)\b"
    r"|\b(?:previous|past|prior|former) employers?\b|\byour (?:job )?titles?\b|\btitle at\b"
    r"|\byour time at\b",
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
#: "2019-2022", "2019 to 2022", "2024-present": two of them make an employment history.
_YEAR_RANGE = re.compile(
    r"\b(?:19|20)\d{2}\s*(?:-|–|—|to|until|till|through)\s*"
    r"(?:(?:19|20)\d{2}|present|now|today|current)\b",
    re.I,
)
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
    """Two year ranges, or two sentences (or at least half of them) saying where
    the candidate worked and when."""
    if len(_YEAR_RANGE.findall(text)) >= 2:
        return True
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
#: A clause set off by a dash or brackets. A comma clause is refused unless it
#: joins a second question: "…, and why?", "…, and how did you resolve them?".
_CLAUSE_MARK = re.compile(r"\s[-–—]+\s|[–—()\[\]]")
_COORDINATED = re.compile(r"(?:and|or)\s+(?:what|how|why|when|where|which|who|whose)\b", re.I)
#: "you" followed by a state or a report of what was said: a premise about the
#: candidate ("you're senior", "you said you led"). Preceded by an auxiliary
#: ("would you have") it is the question itself. A plain past action ("the team
#: you led") refers back to the answer and is allowed (brief 46).
_CLAIM = re.compile(
    r"\b(\w+\s+)?you(?:'re|'ve| are| have| were| had| hold| need| qualify| own"
    r"| said| told| mentioned| described| explained| noted| claimed| stated)\b",
    re.I,
)
_PREMISE = re.compile(r"\b(?:since|as|because|given(?: that)?|now that) you\b", re.I)
#: Context the model adds about the candidate: "given your experience", "as the lead".
_CONTEXT = re.compile(
    r"\b(?:given|considering)\b|\bas (?:a|an|the|your)\b"
    r"|\bwith (?:all )?your (?:experience|role|background|seniority|title|position|level"
    r"|status|history|years|tenure|career|skills?|expertise|record)\b",
    re.I,
)
#: A generated fact about the candidate's employment: "who hired you", "you joined".
_EMPLOYMENT_PREMISE = re.compile(
    r"\b(?:hired|employed|promoted|recruited|fired) you\b"
    r"|\byou (?:joined|left|worked (?:at|for)|were (?:hired|employed|promoted|at|with))\b",
    re.I,
)
_AUXILIARY_WORDS = (
    "would could should did do does can will might may must have has had were are was is shall"
)
_AUXILIARIES = frozenset(_AUXILIARY_WORDS.split())
#: Praise as a family. "great" alone is a fair word in a question ("Why was that
#: great?"); "a great", "such a great", "your great" is the model's verdict.
_PRAISE = re.compile(
    r"\b(?:nice|good job|well done|impress\w*|excellent|awesome|amazing|fantastic|brilliant"
    r"|wonderful|outstanding|thanks|thank you|glad|congrat\w*|kudos)\b"
    r"|\b(?:a|such a|your|so|really|very|truly) great\b",
    re.I,
)
_SENTENCE_BREAK = re.compile(r"[.!;:]\s")


def _claims_about_the_candidate(text: str) -> bool:
    if _PREMISE.search(text) or _CONTEXT.search(text) or _EMPLOYMENT_PREMISE.search(text):
        return True
    for match in _CLAIM.finditer(text):
        before = (match.group(1) or "").strip().lower()
        if before not in _AUXILIARIES:
            return True
    return False


def _one_plain_clause(line: str) -> bool:
    """No dash or bracket clause, and no comma clause but one joining a second question."""
    if _CLAUSE_MARK.search(line):
        return False
    _question, *tails = line.split(",")
    return all(_COORDINATED.match(tail.strip()) for tail in tails)


def allowed_followup(text: str) -> bool:
    """One genuine interviewer question, validated positively.

    A single sentence that opens with an interrogative, carries no added
    clause, and ends with its only question mark; at most MAX_FOLLOWUP_WORDS
    words; no premise about the candidate, no year, no praise and no §2.2
    topic. Anything else is refused, and the local template asks.
    """
    line = " ".join(text.split())
    if not 0 < len(line) <= MAX_FOLLOWUP_CHARS or len(line.split()) > MAX_FOLLOWUP_WORDS:
        return False
    if not _OPENER.match(line) or not _one_plain_clause(line):
        return False
    if not line.endswith("?") or line.count("?") != 1 or _SENTENCE_BREAK.search(line):
        return False
    if _claims_about_the_candidate(line) or _PRAISE.search(line) or _YEAR.search(line):
        return False
    return not _protected_question(line)
