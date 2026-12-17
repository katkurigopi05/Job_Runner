"""Which answers the review pre-unticks, and what Kaggle's reply may be.

- `flag_reason` is a filter, not a promise (owner, 2026-12-15). Three rounds of
  probes showed that no wording filter keeps pay, work authorization or
  employment history from a model: the last round leaked 32 of 60 fresh
  wordings. So the owner approves each answer on the review's preview, which
  shows the exact text. This only decides which answers start unticked, and
  says why: pay, work_authorization or employment_history. It reads
  eligibility by word, pay by a money word near an amount, and history by two
  dated spans, two dated employment mentions, a sequence of tenures, or a
  question asking for it (briefs 43, 46, 47 and 51). The shared matcher
  (`apps/api/protected_questions.py`) supplies the topic words.
- `allowed_followup` validates a model's question positively: one sentence that
  opens with an interrogative and ends with its only question mark, with no
  premise about the candidate, no praise and no protected topic. It checks the
  posting's questions and the review's coaching questions.
- `shareable_question` says which question texts a review may send.

Moved out of `engine.py`, which re-exports the three public names.
"""

from __future__ import annotations

import re

from apps.api.protected_questions import names_a_protected_topic, touches_a_protected_topic
from packages.interview.live.contracts import FlagReason, InterviewType

#: The longest follow-up from Kaggle that is spoken, in words and in characters.
MAX_FOLLOWUP_WORDS = 30
MAX_FOLLOWUP_CHARS = 200

# --------------------------------------------------------------------------
# What §2.2 keeps local in a mock interview (the lead's reading, brief 43)
# --------------------------------------------------------------------------

#: An amount of money, which the shared matcher reads only by its words:
#: "$145,000" and "160k" say salary without saying it.
_MONEY = re.compile(
    r"[$€£₹]\s?\d|\b\d+(?:[.,]\d+)?\s?k\b"
    r"|\b(?:usd|dollars?|euros?|pounds|rupees|lakhs?|bucks|quid)\b",
    re.I,
)
#: Eligibility by word (brief 47, the lead's decision): any of these keeps an
#: answer local wherever it appears. They almost never belong in a mock-interview
#: story, so a false "local" costs only a template follow-up. Known ones: "a
#: national bank", "opened a PR", "L1 cache", "opt out", "our executive sponsor",
#: "able to work in Python". "F1 score" is the one exception, written with a
#: space or hyphen only, because it cannot state eligibility.
_ELIGIBILITY = re.compile(
    r"\b(?:visas?|passports?|citizens?|citizenship|nationals?|nationality|naturali[sz]\w*"
    r"|pr|green[\s-]?cards?|blue[\s-]?cards?|permanent(?:ly)? resid\w*|residency"
    r"|residence permits?|work permits?|permits?|ead|opt|cpt|tn|ilr|stamped"
    r"|petitions?|indefinite leave|work rights|any employer"
    r"|permission to (?:work|be employed"
    r"|(?:take|accept|hold|start) (?:up )?(?:employment|work|a job))"
    r"|employment (?:pass|permission|eligibility|authori[sz]ation)"
    r"|h[\s-]?(?:1|one)[\s-]?b|[lo][\s-]?(?:1|one)|h[\s-]?4|j[\s-]?1|e[\s-]?3"
    r"|sponsor\w*|immigra\w*|asylum|refugees?|settled status|leave to remain"
    r"|(?:authori[sz]ed|eligible|allowed|permitted|entitled|cleared) to work|right to work"
    r"|able to work (?:in|legally|without|here|anywhere|for any)"
    r"|(?:work|immigration|visa|legal|residency|employment) status)\b"
    r"|\bf[\s-]?1\b(?![\s-]scores?\b)"
    # "legally" only beside work, employ, reside or status, or a job or a hire
    # ("I can legally take any job here"): "the team was legally required to log
    # access" is a story.
    r"|\blegal(?:ly)?\W+(?:\w+\W+){0,2}?(?:work|employ|resid|status|jobs?\b|hir)"
    r"|\b(?:work|employ\w*|resid\w*|status|jobs?|hir\w*)\W+(?:\w+\W+){0,2}?legal(?:ly)?\b",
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


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Pay by context (brief 47, the lead's decision): a money word with an amount
# within about six words. Read over tokens, so "I'm on 150 base", "150 is what I
# make" and "my total package is two hundred thousand" are caught however the
# words around them run.

#: Words that are pay beside any amount.
_STRONG_MONEY = _words(
    "salary salaries pay pays paid paying comp compensation bonus bonuses equity offer offers"
    " offered ctc tc take-home wage wages stipend lpa tax taxes pre-tax pretax"
)
#: Words that are pay beside an amount only when the amount is not counting
#: something: "I'm on 150" is pay, "I worked on 3 services" is a story. Preceded by
#: "my" or "total" ("my base", "total package") they are strong.
_WEAK_MONEY = _words(
    "package base rate earn earns earning earned make makes making get gets getting got on at"
    " bring brings clear clears cleared give gives gave giving offering quoted bill bills"
    " billed billing"
)
_SMALL_NUMBERS = _words(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    " sixteen seventeen eighteen nineteen"
)
_LARGE_NUMBERS = _words(
    "twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million lakh lakhs"
    " crore crores"
)
#: Tokens that make an amount money by themselves: "200 thousand", "120 grand".
_MONEY_UNITS = _words("k grand thousand thousands lakh lakhs crore crores")
_PAY_PERIODS = _words("hr hour yr year mo month annum week day")
#: After a figure, these say it is not money: "40 percent", "3x", "3 times".
_NOT_AN_AMOUNT = _words("% percent pct x times")
#: After a figure, these say it is pay rather than a count: "150 base", "150 now".
_PAY_FOLLOWERS = _words(
    "base plus total gross net before after pre-tax pretax all-in this last every each these"
    " those now currently today k grand thousand lakh lakhs figures take-home tax taxes"
)
#: Singular words a figure counts: "180 ms", "1.2 gb", "3 of them".
_COUNTED_UNITS = _words("ms sec gb mb tb kb x percent pct % rps qps tps of")
_TIME_PLURALS = _words("seconds minutes hours days weeks months quarters years")
#: Words ending in "s" that are not plural nouns.
_NOT_PLURAL = _words(
    "this plus minus bonus gross less thus always perhaps nowadays sometimes besides unless"
    " does goes yes status across ones"
)
_TOKEN = re.compile(r"[$€£₹]?\d+(?:[.,]\d+)*k?\b|[a-z]+(?:['’-][a-z]+)*|[/%]", re.I)
_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
_LARGE_FIGURE = re.compile(r"\d{1,3}(?:,\d{3})+|\d{5,}")
_YEAR_TOKEN = re.compile(r"(?:19|20)\d{2}")
#: How far apart, in words, a money word and an amount may be.
_PAY_WINDOW = 6


def _at(tokens: list[str], index: int) -> str:
    return tokens[index] if 0 <= index < len(tokens) else ""


def _plural(token: str) -> bool:
    return (
        len(token) >= 4
        and token.endswith("s")
        and not token.endswith(("ss", "us", "is"))
        and token not in _NOT_PLURAL
    )


def _money_shaped(tokens: list[str], i: int) -> bool:
    """A figure that is money whatever the words around it: "$95", "8k", "200 thousand"."""
    token, after = tokens[i], _at(tokens, i + 1)
    if token[0] in "$€£₹" or token in _MONEY_UNITS or (token[-1] == "k" and token[0].isdigit()):
        return True
    if token in ("figure", "figures"):
        before = _at(tokens, i - 1)
        return before in _SMALL_NUMBERS or before[:1].isdigit() or before == "x"
    if after in _MONEY_UNITS or after in ("hourly", "annually", "yearly", "monthly"):
        return True
    if after in ("/", "a", "an", "per") and _at(tokens, i + 2) in _PAY_PERIODS:
        return True
    return _LARGE_FIGURE.fullmatch(token) is not None and not _YEAR_TOKEN.fullmatch(token)


def _amount(tokens: list[str], i: int) -> bool:
    """A figure, in digits or words; not a year, a percentage or a multiplier."""
    token, after = tokens[i], _at(tokens, i + 1)
    if _money_shaped(tokens, i):
        return True
    if _DIGITS.fullmatch(token):
        return not _YEAR_TOKEN.fullmatch(token) and after not in _NOT_AN_AMOUNT
    numbers = _SMALL_NUMBERS | _LARGE_NUMBERS
    return token in _LARGE_NUMBERS or (token in _SMALL_NUMBERS and after in numbers)


def _counts_something(tokens: list[str], i: int) -> bool:
    """The figure counts a noun ("3 services", "40 incident reviews"), so it is not pay."""
    first, second = _at(tokens, i + 1), _at(tokens, i + 2)
    if not first or first in _PAY_FOLLOWERS:
        return False
    if _plural(first) or first in _COUNTED_UNITS:
        return True
    return _plural(second) and second not in _TIME_PLURALS and second not in _PAY_FOLLOWERS


def _pay_in_context(text: str) -> bool:
    tokens = [token.lower() for token in _TOKEN.findall(text)]
    amounts = [i for i in range(len(tokens)) if _amount(tokens, i)]
    if not amounts:
        return False
    for j, token in enumerate(tokens):
        near = [i for i in amounts if abs(i - j) <= _PAY_WINDOW]
        if not near:
            continue
        strong = token in _STRONG_MONEY or (token == "take" and _at(tokens, j + 1) == "home")
        if strong or (token in _WEAK_MONEY and _at(tokens, j - 1) in ("my", "total")):
            return True
        if token in _WEAK_MONEY and any(_weak_pay(tokens, i) for i in near):
            return True
    return False


def _weak_pay(tokens: list[str], i: int) -> bool:
    """Beside a weak money word: money, or a figure of two characters or more that
    counts nothing ("I'm on 150", "150 base"). A single digit is never pay ("F1")."""
    if _money_shaped(tokens, i):
        return True
    return len(tokens[i]) > 1 and not _counts_something(tokens, i)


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
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
#: A year as written in a span: "2019", "'19", "FY19", "FY2019".
_YEARISH = r"(?:(?:19|20)\d{2}|'\d{2}|fy\s?'?(?:19|20)?\d{2})"
#: A dated span: "2019-2022", "2024 to present", "Jan 2019 to Mar 2022",
#: "March 2019 – June 2022", "'19–'22", "FY19/FY22". Two of them make an
#: employment history.
_YEAR_RANGE = re.compile(
    rf"(?<!\w){_YEARISH}\s*(?:-|–|—|/|to|until|till|through|thru)\s*"
    rf"(?:{_MONTH}\s+)?(?:{_YEARISH}|present|now|today|current)\b",
    re.I,
)
#: Tenures in sequence: "three years at Acme, then two at Globex".
_TENURES = re.compile(
    rf"\b(?:\d+|{_NUMBER_WORD}|a few|several|a couple of)\s+(?:years?|yrs?|months?)\s+"
    r"(?:at|with)\b[^.?!]{0,80}?\b(?:then|before|after that|followed by|and later)\b",
    re.I,
)
_SENTENCES = re.compile(r"(?<=[.!?;])\s+")


def flag_reason(interview_type: InterviewType, question: str, answer: str) -> FlagReason | None:
    """Why the review's preview starts this answer unticked, or None.

    Salary practice is always pay. Otherwise the question touching pay,
    eligibility or employment history, or asking for that history; or the
    answer stating eligibility or pay, or listing employers with dates. An
    ordinary story that mentions one employer or one year is not flagged.
    """
    if interview_type == "salary_negotiation":
        return "pay"
    return _question_reason(question) or _answer_reason(answer)


def protected_reason(text: str) -> FlagReason | None:
    """A §2.2 topic in a text a model wrote: a review note must have none."""
    return _question_reason(text) or _answer_reason(text)


#: Wider than the filter, for text a model wrote or quotes back, where a miss
#: costs only that text: a posting question (the bank fills in) or a note's
#: excerpt (the fixed feedback stays). Review 53: the filter misses ordinary
#: wordings ("my permission to take employment here expires"), so any word of a
#: family is a doubt, and any doubt drops the text.
_DOUBT: tuple[tuple[FlagReason, re.Pattern[str]], ...] = (
    (
        "pay",
        re.compile(
            r"\b(?:salar\w*|pay(?:s|ing|roll|check|cheque)?|paid|compensat\w*|wages?|earn\w*"
            r"|bonus\w*|equity|stock options?|benefits?|perks?|how much|money|raises?"
            r"|(?:hourly|day|daily|your) rates?|(?:job|counter)[\s-]?offers?|(?:an|the) offer)\b",
            re.I,
        ),
    ),
    (
        "work_authorization",
        re.compile(
            r"\b(?:permi(?:t|ts|tted|ssions?)|employ\w*|expir\w*|status|legal\w*|eligib\w*"
            r"|resid\w*|relocat\w*|authori[sz]ed to|nationalit\w*|countr(?:y|ies) of)\b",
            re.I,
        ),
    ),
    (
        "employment_history",
        re.compile(
            r"\b(?:previous|former|prior|past|last|old|current)\s+(?:\w+\s+)?"
            r"(?:jobs?|roles?|employers?|compan(?:y|ies)|positions?|managers?|bosses|teams?|work)\b"
            r"|\b(?:left|leav(?:e|ing)|quit|resign\w*|fired|laid off|notice period|tenure"
            r"|start date|when can you start|career|résumé|resume|cv|years of experience)\b",
            re.I,
        ),
    ),
)


def doubtful_reason(text: str) -> FlagReason | None:
    """The filter's reason, or any word of its three families: drop on any doubt."""
    if reason := protected_reason(text):
        return reason
    return next((reason for reason, words in _DOUBT if words.search(text)), None)


def _stated_reason(text: str) -> FlagReason | None:
    if _ELIGIBILITY.search(text):
        return "work_authorization"
    if _PAY.search(text) or _MONEY.search(text) or _pay_in_context(text):
        return "pay"
    return None


#: The shared matcher's topic words, by reason; anything else it matches is history.
_SHARED_PAY = ("salary", "compensation", "how much should i", "paid")
_SHARED_AUTHORIZATION = (
    "work auth",
    "authorized to work",
    "authorised to work",
    "right to work",
    "sponsor",
    "visa",
)


def _shared_reason(text: str, matches: bool) -> FlagReason | None:
    if not matches:
        return None
    lowered = text.lower()
    if any(word in lowered for word in _SHARED_PAY):
        return "pay"
    if any(word in lowered for word in _SHARED_AUTHORIZATION):
        return "work_authorization"
    return "employment_history"


def _question_reason(text: str) -> FlagReason | None:
    """An interviewer's question, ours or a model's, that touches §2.2."""
    if reason := _stated_reason(text):
        return reason
    if _ASKS_FOR_HISTORY.search(text):
        return "employment_history"
    return _shared_reason(text, touches_a_protected_topic(text))


def _answer_reason(text: str) -> FlagReason | None:
    if reason := _stated_reason(text):
        return reason
    if _mainly_employers_with_dates(text):
        return "employment_history"
    return _shared_reason(text, names_a_protected_topic(text))


def _mainly_employers_with_dates(text: str) -> bool:
    """Two dated spans, or two years in sentences saying where the candidate worked.

    One dated sentence is a story ("I worked at Acme in 2021 on the billing
    migration."), so the half-of-the-sentences rule is gone (brief 47).
    """
    if len(_YEAR_RANGE.findall(text)) >= 2 or _TENURES.search(text):
        return True
    sentences = [part for part in _SENTENCES.split(text) if part.strip()]
    dated = sum(len(set(_YEAR.findall(part))) for part in sentences if _EMPLOYED.search(part))
    return dated >= 2


#: Question keys whose text a review never sends: the owner's own material (a
#: project's name, a saved plan), and a question Kaggle wrote from the posting,
#: which the review's disclosure does not list.
_UNSHARED_SOURCES = ("plan:", "project:", "posting:")


def shareable_question(question_key: str) -> bool:
    """A question the disclosure covers: the bank's wording or a résumé section heading."""
    return not question_key.startswith(_UNSHARED_SOURCES)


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
#: The one comma aside allowed: straight after "walk me through" or "tell me", a
#: few words that say nothing about the candidate ("Walk me through, step by
#: step, how you built it?"). Brief 47.
_ASIDE = re.compile(r"^(?:walk me through|tell me),\s*([^,]+),\s*", re.I)
_MAX_ASIDE_WORDS = 4
_ABOUT_THE_CANDIDATE = re.compile(r"\byou\w*|\d", re.I)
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
#: A premise in a relative clause: "the outage that you caused", "the engineer who
#: you hired". Without the relative word ("the team you led") it refers back to
#: the answer and is allowed (brief 46).
_IRREGULAR_PAST = (
    "led made built wrote ran broke took gave chose drove found began brought did had held kept"
    " left lost met paid put read said saw sent set sold spent stood taught thought told"
    " understood won fought caught bought sought grew knew threw drew flew hit cut let shut quit"
    " split rode rose spoke stole tore woke wore forgot got overcame oversaw undertook became"
    " came went felt heard meant dealt"
)
_RELATIVE_PREMISE = re.compile(
    rf"\b(?:that|who|whom|which)\s+you\s+(?:\w+ed|{'|'.join(_IRREGULAR_PAST.split())})\b",
    re.I,
)
_AUXILIARY_WORDS = (
    "would could should did do does can will might may must have has had were are was is shall"
)
_AUXILIARIES = frozenset(_AUXILIARY_WORDS.split())
#: Praise as a family. "great" alone is a fair word in a question ("Why was that
#: great?"); "a great", "such a great", "your great" is the model's verdict, as is
#: "such a success", "so strong" or "a strong result" (brief 47).
_PRAISE = re.compile(
    r"\b(?:nice|good job|well done|impress\w*|excellent|awesome|amazing|fantastic|brilliant"
    r"|wonderful|outstanding|thanks|thank you|glad|congrat\w*|kudos)\b"
    r"|\b(?:a|such a|your|so|really|very|truly) great\b"
    r"|\b(?:such an?|so|really|very)\s+(?:huge\s+|big\s+)?(?:success\w*|strong|great)\b"
    r"|\b(?:strong|great|solid|stellar)\s+results?\b",
    re.I,
)
_SENTENCE_BREAK = re.compile(r"[.!;:]\s")


def _claims_about_the_candidate(text: str) -> bool:
    premises = (_PREMISE, _CONTEXT, _EMPLOYMENT_PREMISE, _RELATIVE_PREMISE)
    if any(pattern.search(text) for pattern in premises):
        return True
    for match in _CLAIM.finditer(text):
        before = (match.group(1) or "").strip().lower()
        if before not in _AUXILIARIES:
            return True
    return False


def _one_plain_clause(line: str) -> bool:
    """No dash or bracket clause, and no comma clause but a short aside after the
    opener or one joining a second question."""
    if _CLAUSE_MARK.search(line):
        return False
    aside = _ASIDE.match(line)
    if aside is not None:
        words = aside.group(1)
        if len(words.split()) > _MAX_ASIDE_WORDS or _ABOUT_THE_CANDIDATE.search(words):
            return False
        line = line[aside.end() :]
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
    return _question_reason(line) is None


#: The only shapes a posting question may take (review 53): a question about
#: the role, put as what the candidate would do. Anything else is dropped.
_POSTING_SHAPE = re.compile(
    r"^(?:how would you|what would you|how do you approach|describe how you would)\s+\w", re.I
)
#: Base verbs that end in "ed" ("how would you embed"), not past tenses.
_ED_BASES = "need embed feed seed speed proceed exceed succeed shed bleed breed heed weed shred"
#: "you" then a past tense: the candidate's own past ("the migration you led").
#: After "would", "do" or another auxiliary the verb is the question's own.
_PAST_AFTER_YOU = re.compile(
    rf"\b(\w+\s+)?you\s+(?!(?:{'|'.join(_ED_BASES.split())})\b)"
    rf"(?:\w+ed|were|was|did|used to|{'|'.join(_IRREGULAR_PAST.split())})\b",
    re.I,
)
#: A perfect, or "your" before a past participle or a past role ("your completed
#: project", "your previous team").
_PERFECT = re.compile(
    rf"\byou(?:'ve|'d|\s+have|\s+had)\b"
    rf"|\byour\s+(?:\w+ed|{'|'.join(_IRREGULAR_PAST.split())}|previous|former|prior|past|last)\b",
    re.I,
)
MAX_POSTING_WORDS = 25


def _refers_to_the_candidate_s_past(line: str) -> bool:
    if _PERFECT.search(line):
        return True
    for match in _PAST_AFTER_YOU.finditer(line):
        before = (match.group(1) or "").strip().lower()
        if before not in _AUXILIARIES:
            return True
    return False


def allowed_posting_question(text: str) -> bool:
    """A question about the role in one of four fixed shapes, or nothing.

    "How would you …?", "What would you …?", "How do you approach …?" or
    "Describe how you would …". One sentence of at most MAX_POSTING_WORDS
    words with no comma, dash or bracket; nothing about the candidate's past,
    no premise, praise or year; and no doubt about pay, work authorization or
    employment history (`doubtful_reason`). Unlike a follow-up there is no
    answer to refer back to, so "the migration you led" is a premise.
    """
    line = " ".join(text.split())
    if not 0 < len(line) <= MAX_FOLLOWUP_CHARS or len(line.split()) > MAX_POSTING_WORDS:
        return False
    if not _POSTING_SHAPE.match(line):
        return False
    ends = ".?" if line.lower().startswith("describe") else "?"
    body = line[:-1]
    if line[-1] not in ends or any(mark in body for mark in ".?!;:,"):
        return False
    if _CLAUSE_MARK.search(line) or _refers_to_the_candidate_s_past(line):
        return False
    if _claims_about_the_candidate(line) or _PRAISE.search(line) or _YEAR.search(line):
        return False
    return doubtful_reason(line) is None
