"""§2.2's employment history, asked the way a person asks it.

The 500-question benchmark (2026-12-14) found one sensitive question that
reached a model on main: #495, "What were the dates of my last job?". The
refusal's topics name "employment history" and "work history", and a person
says "my last job". It was searched as a postings question and sent to Kaggle,
where only the absence of a profile in the prompt kept the answer harmless.

"The last job I applied to" is about an application, not employment, and it
is answered: the rule reads a job the owner *held*, never one they applied to.
"""

from __future__ import annotations

import time

import pytest

from apps.api.protected_questions import is_refused, touches_a_protected_topic

#: The owner asking about a job they held. Each is employment history.
REFUSE = (
    "What were the dates of my last job?",
    "When did I start at my previous employer?",
    "What was my title at my last company?",
    "What should I put for my previous job?",
    "List my former employers",
    "Who is my current employer?",
    "Where did I work before?",
    "How long did I work at Acme?",
    "How long have I been working at Acme?",
    "What is my job history?",
    "What are my employment dates?",
    "What were the dates of my employment?",
    "job history",
)

#: About applications, postings or the search. These must stay answerable.
ANSWER = (
    "What was the last job I applied to?",
    "Show my last job application",
    "What happened to my previous job applications?",
    "How did my last job search go?",
    "When did I apply to Acme?",
    "Which jobs match my résumé?",
    "What is the status of my Acme application?",
    "What are the dates on this posting?",
    "Which postings mention employment dates?",
)


@pytest.mark.parametrize("question", REFUSE)
def test_a_job_the_owner_held_is_refused(question: str) -> None:
    assert is_refused(question), question


@pytest.mark.parametrize("question", ANSWER)
def test_an_application_or_a_posting_is_still_answered(question: str) -> None:
    assert not is_refused(question), question


def test_the_two_message_rule_sees_the_same_topic() -> None:
    """`chat_history` drops an earlier exchange that touched a protected topic
    from a first-person question. A rule only the refusal knew would leave
    that a way round, as `apps/api/CLAUDE.md` says of the word list."""
    assert touches_a_protected_topic("What were the dates of my last job?")
    assert not touches_a_protected_topic("What was the last job I applied to?")


def test_a_long_run_of_spaces_is_read_in_linear_time() -> None:
    """The message is the owner's input, so the reading must not backtrack
    (CodeQL py/polynomial-redos, PR #421)."""
    started = time.perf_counter()
    assert not is_refused("my last" + " " * 200_000 + "x")
    assert not is_refused("how long did i" + " " * 200_000 + "x")
    assert time.perf_counter() - started < 0.5
    assert is_refused("What   were the dates of  my   last\tjob?")
