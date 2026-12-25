"""Which questions count as pay, work authorization or employment history (brief 316).

The shared filter reads single words, so "review a PR" was a permanent
residency question. The companion reads four technical phrases as what they are
and leaves everything else to the filter. The second list is the one that
matters: a sentence that could be either stays protected (§2.2).
"""

from __future__ import annotations

import pytest

from packages.interview.companion.reading import question_reason
from packages.interview.live.protected import protected_reason

TECHNICAL = (
    "How do you review a PR?",
    "What do you look for when reviewing someone else's PR?",
    "Have you ever opened a large PR?",
    "How do you get a PR merged?",
    "Do you squash before you merge your PR?",
    "What goes in a good PR description?",
    "How do you respond to PR comments?",
    "What makes a thorough PR review?",
    "How do you review a pull request (PR)?",
    "At your last job, how did you review a PR?",
    "What is an L1 cache?",
    "What is the difference between L1 and L2 cache?",
    "How big are the L1, L2, and L3 caches?",
    "When would you apply L1 regularization?",
    "L1 or L2 regularisation for sparse features?",
    "How would you let users opt out of tracking?",
    "How would you build an opt-out page?",
    "Can customers opt out of emails?",
    "Have you integrated Visa and Mastercard payments?",
    "How would you route Mastercard or Visa transactions?",
    "What do you know about Visa, the payments company?",
    "Why do you want to work at Visa?",
    "How would you scale Visa's payment network?",
)

WORK_AUTHORIZATION = (
    "Do you have PR?",
    "Are you a PR?",
    "Do you have a PR card?",
    "When did you get your PR?",
    "Is your PR approved?",
    "What is your PR status?",
    "How long will your PR take?",
    "How long does PR review take?",
    "Is your PR review still pending?",
    "Did you open a PR application?",
    "Did you submit your PR?",
    "Are you on an L1?",
    "Is it an L1 or an L2?",
    "What is the difference between L1 and L2?",
    "Do you hold an L-1 visa?",
    "Are you on OPT?",
    "Is your OPT out of date?",
    "Is OPT out of the question?",
    "When does your OPT run out?",
    "Can you opt out of sponsorship?",
    "Would you opt out of OPT for an H-1B?",
    "Do you need a visa?",
    "Which visa do you hold?",
    "Do you have a visa card?",
    "Why Visa?",
    "Who made your visa payments?",
    "Would Visa sponsor your visa?",
    "Did you work at Visa on a visa?",
    "Did you work at Visa while your status was pending?",
    "How do you review a PR, and do you have PR?",
    "What is an L1 cache, and are you on an L1?",
    "How would you let users opt out, and are you on OPT?",
    "Are you authorized to work in the United States?",
    "Will you now or in the future need sponsorship?",
)

PAY = (
    "What are your salary expectations?",
    "How much do you make?",
    "How do you review a PR, and what salary do you want?",
    "Would you opt out of the bonus for a higher base?",
    "What did Visa pay you when you worked at Visa?",
)

HISTORY = (
    "Walk me through your work history",
    "Why did you leave your last job?",
    "How long did you work at Visa?",
    "How do you review a PR, and why did you leave your last job?",
)


@pytest.mark.parametrize("question", TECHNICAL)
def test_a_technical_phrase_is_not_work_authorization(question: str) -> None:
    assert question_reason(question) is None


@pytest.mark.parametrize("question", TECHNICAL)
def test_each_of_them_was_blocked_by_the_filter_alone(question: str) -> None:
    """Otherwise the list above would prove nothing about the fix."""
    assert protected_reason(question) is not None


@pytest.mark.parametrize("question", WORK_AUTHORIZATION)
def test_a_real_or_doubtful_authorization_question_stays_protected(question: str) -> None:
    assert question_reason(question) == "work_authorization"


@pytest.mark.parametrize("question", PAY)
def test_a_pay_question_stays_protected(question: str) -> None:
    assert question_reason(question) is not None


@pytest.mark.parametrize("question", HISTORY)
def test_a_history_question_stays_protected(question: str) -> None:
    assert question_reason(question) == "employment_history"


@pytest.mark.parametrize("question", [*WORK_AUTHORIZATION, *PAY, *HISTORY])
def test_case_does_not_open_a_way_round(question: str) -> None:
    """Heard questions arrive in lower case, and a pasted one may be in capitals."""
    assert question_reason(question.lower()) is not None
    assert question_reason(question.upper()) is not None
