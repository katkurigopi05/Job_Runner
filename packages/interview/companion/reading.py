"""Whether a question touches §2.2, once four technical phrases are read as what they are.

The live interview's filter (`protected.protected_reason`) reads single words and
over-blocks on purpose: in a mock interview a false "protected" costs a template
question. Here it costs the owner an answer in a real interview, so "review a PR",
"L1 cache", "opt out" and Visa the payments company are put into plain words first,
and the filter then reads the whole sentence again.

Only a phrase that has one meaning is rewritten. "Your PR", "PR review" without an
article, "L1 and L2" with no cache, and "OPT out of date" could each be either, so
they stay protected. The page says how a question was read and how to reword it.
"""

from __future__ import annotations

import re

from packages.interview.live.contracts import FlagReason
from packages.interview.live.protected import protected_reason

_REVIEWING = (
    r"(?:review(?:s|ed|ing)?|open(?:s|ed|ing)?|rais(?:e|es|ed|ing)"
    r"|merg(?:e|es|ed|ing)|rebas(?:e|es|ed|ing)|squash(?:es|ed|ing)?|revert(?:s|ed|ing)?)"
)
#: What is done to code and never to a residency application.
_MERGING = r"(?:merg(?:e|es|ed|ing)|rebas(?:e|es|ed|ing)|squash(?:es|ed|ing)?|revert(?:s|ed|ing)?)"
_SOMEONES = (
    r"(?:a|each|every|another|(?:someone|somebody)(?: else)?['’]s"
    r"|(?:a |another )?(?:teammate|colleague|co-?worker)['’]s)"
)
_SIZE = r"(?:(?:big|large|huge|small|long|draft|risky)\s)?"
_NOT_RESIDENCY = (
    r"(?!\s(?:application|card|status|case|process|petition|approval|filing|holder|visa)s?\b)"
)
_PULL_REQUEST = re.compile(
    rf"\b{_REVIEWING}\s{_SOMEONES}\s{_SIZE}pr\b{_NOT_RESIDENCY}"
    rf"|\b{_MERGING}\s(?:the|your|my|our|that|this)\s{_SIZE}pr\b{_NOT_RESIDENCY}"
    r"|\bpr\s(?:\w+\s){0,2}merged\b"
    r"|\bpr\s(?:descriptions?|comments?|templates?|diffs?|reviewers?|reviews)\b"
    r"|\b(?:a|an|in|during|good|thorough)\spr\sreview\b"
    r"|\bpull requests?\s\(prs?\)"
    r"|\b(?:github|gitlab|bitbucket)\spr\b|\bpr\s(?:on|in)\s(?:github|gitlab|bitbucket)\b",
    re.I,
)
_LEVEL_ONE = re.compile(
    r"\bl-?1\b(?:(?:\s?(?:,|/|&|\band\b|\bor\b|\bvs\b\.?|\bversus\b))+\s?l-?[234]\b)*"
    r"\s(?:(?:cpu|data|instruction|processor)\s)?"
    r"(?:cach(?:e|es|ed|ing)|regulari[sz]\w*|norm|penalty|loss)\b",
    re.I,
)
#: The space form after "your", "on" or "is" may be OPT, the work permit.
_OPT_OUT = re.compile(
    r"(?:\bopt-out\b"
    r"|(?<!\byour )(?<!\bmy )(?<!\btheir )(?<!\bon )(?<!\bis )(?<!\bwas )(?<!\bstem )\bopt out\b)"
    r"(?!\sof\s(?:\w+\s)?(?:date|time|status|equity|benefits?|insurance|sponsor\w*|pay\w*)\b)",
    re.I,
)
_CARD_BRANDS = r"(?:mastercard|amex|american express|paypal|stripe|rupay|unionpay)"
_VISA_COMPANY = re.compile(
    rf"\bvisa(?:,\s?(?:and\s|or\s)?|\s?[/&]\s?|\s(?:and|or)\s){_CARD_BRANDS}\b"
    rf"|\b{_CARD_BRANDS}(?:,\s?(?:and\s|or\s)?|\s?[/&]\s?|\s(?:and|or)\s)visa\b"
    r"|\bvisa,?\sthe\s(?:payments?|card|credit card)\s(?:company|network|processor|brand)\b"
    r"|\bvisa(?:['’]s)?\s(?:payments?|card|debit|credit)\s(?:network|apis?|transactions|numbers?)\b"
    r"|\bvisa\s(?:inc|transactions)\b"
    r"|\b(?:work|working|worked|role|job|team|engineers?|engineering)\sat\svisa\b"
    r"(?=\s?(?:[?.!,;]|$)|\s(?:on|as|for|in|with|when)\b)",
    re.I,
)
#: Each phrase, the word in it that the filter misreads, and that word in plain words.
_PHRASES = (
    (_PULL_REQUEST, re.compile(r"\bprs?\b", re.I), "pull request"),
    (_LEVEL_ONE, re.compile(r"\bl-?1\b", re.I), "level one"),
    (_OPT_OUT, re.compile(r"\bopt[ -]out\b", re.I), "decline"),
    (_VISA_COMPANY, re.compile(r"\bvisa\b", re.I), "the card network"),
)
#: Beside any of these the phrase may be about moving or staying after all.
_MOVING = re.compile(
    r"\b(?:countr(?:y|ies)|abroad|embass(?:y|ies)|consulates?|uscis|e-?verify|status"
    r"|relocat\w*|renew\w*|expir\w*)\b",
    re.I,
)


def _in_plain_words(question: str) -> str:
    for phrase, word, plain in _PHRASES:
        question = phrase.sub(
            lambda found, word=word, plain=plain: word.sub(plain, found[0]),  # type: ignore[misc]
            question,
        )
    return question


def question_reason(question: str) -> FlagReason | None:
    """The §2.2 topic a question touches, or None. Anything in doubt is protected."""
    reason = protected_reason(question)
    if reason is None or _MOVING.search(question):
        return reason
    return protected_reason(_in_plain_words(" ".join(question.split())))
