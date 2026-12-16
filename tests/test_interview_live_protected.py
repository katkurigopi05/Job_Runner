"""What §2.2 keeps off the network in a live interview, and what Kaggle may say.

Unit tests of `engine.stays_local` and `engine.allowed_followup`: no database and
no provider. `test_interview_live_remote.py` checks through the API that a refused
case builds no provider and sends no prompt.

The rule is the lead's reading of §2.2 for a mock interview (brief 43):
- an answer stating eligibility or pay is always local;
- employment history is local when the question asks for it, or when the answer
  is mainly employers with dates;
- an ordinary story that mentions one employer is not, or no follow-up would ever
  be remote.
"""

from __future__ import annotations

import pytest

from packages.interview.live import engine

STORY_QUESTION = "Tell me about a time you disagreed with a teammate."


def _local(answer: str, question: str = STORY_QUESTION) -> bool:
    return engine.stays_local("behavioral", question, answer)


# --------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "I have a green card.",
        "I am a U.S. citizen.",
        "I'm a permanent resident here.",
        "I'm on H-1B status until next spring.",
        "I'm on OPT for another year.",
        "I am authorized to work in Canada.",
        "I'm eligible to work without restrictions.",
        "I don't need sponsorship.",
        "I would need visa sponsorship.",
    ],
)
def test_an_answer_stating_eligibility_stays_local(answer: str) -> None:
    assert _local(answer)


@pytest.mark.parametrize(
    "answer",
    [
        "My compensation expectations are flexible.",
        "My current salary is fine.",
        "My hourly rate is ninety.",
        "I'd expect base pay near one fifty.",
        "I'd want $140,000 or so.",
        "Around 150k, give or take.",
    ],
)
def test_an_answer_stating_pay_stays_local(answer: str) -> None:
    assert _local(answer)


@pytest.mark.parametrize(
    "answer",
    [
        "I worked at Cedar Labs from 2018 to 2021.",
        "I was at Acme from 2015 to 2018, then I joined Birch in 2018 and left in 2021.",
        "I joined Delta in 2019. Before that I worked for Echo from 2016 to 2019.",
    ],
)
def test_an_answer_that_is_mainly_employers_with_dates_stays_local(answer: str) -> None:
    assert _local(answer)


@pytest.mark.parametrize(
    "answer",
    [
        "At my last company we disagreed about the release plan, so I set up a short "
        "review and we shipped a week later.",
        "In my previous role I owned the billing service; when the team split on retries "
        "I wrote both designs up and we picked one together.",
        "From 2019 to 2021 I led the data migration at Acme. The hard part was the "
        "backfill, so I split it into nightly batches. We checked counts after each one, "
        "and finance signed off without a single correction.",
        "I fixed a race in the scheduler.",
    ],
)
def test_an_ordinary_story_that_mentions_an_employer_may_be_sent(answer: str) -> None:
    assert not _local(answer)


# --------------------------------------------------------------------------
# Questions
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "Walk me through your résumé.",
        "Walk me through your resume, starting with your first role.",
        "Why did you leave your last role?",
        "Can you explain the gap in your résumé?",
        "What were your dates of employment at your last company?",
        "Are you authorized to work in this country?",
        "What salary are you looking for?",
    ],
)
def test_a_question_asking_for_history_eligibility_or_pay_stays_local(question: str) -> None:
    assert _local("I started in support and moved to engineering.", question)


def test_a_question_about_work_done_at_a_last_company_may_be_sent() -> None:
    assert not _local("We cut the build time in half.", "What did you ship at your last company?")


def test_salary_practice_always_stays_local() -> None:
    assert engine.stays_local("salary_negotiation", "How would you open?", "Politely.")


def test_only_bank_and_resume_heading_questions_are_shared() -> None:
    assert engine.shareable_question("beh-conflict-01")
    assert engine.shareable_question("resume:experience")
    assert not engine.shareable_question("project:7:walk")
    assert not engine.shareable_question("plan:0123456789abcdef")


# --------------------------------------------------------------------------
# What Kaggle's reply may be
# --------------------------------------------------------------------------

THIRTY_WORDS = "Which " + "small " * 27 + "detail mattered?"


@pytest.mark.parametrize(
    "reply",
    [
        "Which puzzle did you solve most recently?",
        "What would you change about that design, and why?",
        "How did you measure the result?",
        "Why did that approach work?",
        "Who else was involved in the decision?",
        "When did you notice the problem?",
        "Tell me more about the test plan?",
        "Walk me through the first step?",
        "Could you give an example of a trade-off?",
        "What did the rollback you planned involve?",
        THIRTY_WORDS,
    ],
)
def test_a_genuine_interviewer_question_is_allowed(reply: str) -> None:
    assert len(THIRTY_WORDS.split()) == 30
    assert engine.allowed_followup(reply)


@pytest.mark.parametrize(
    "reply",
    [
        # The reviewer's three shapes: a claim, feedback, a protected question.
        "You led the migration, what changed afterward?",
        "Nice work, what would you do next?",
        "Which state issued your green card?",
        # A premise about the candidate.
        "How did it go after you said you led the team?",
        "Since you're a citizen, which team appeals to you?",
        "Which library is your favourite, given that you have five years of Python?",
        # Feedback or praise inside the question.
        "What made that such a great result?",
        "Thanks, what happened next?",
        # Protected topics.
        "Do you need sponsorship to start?",
        "What salary are you hoping for?",
        "Why did you leave your last job?",
        # Not one question.
        "Tell me more about that.",
        "Nice. What did you learn?",
        "What did you build? Who used it?",
        "So, what did you learn?",
        "Which " + "small " * 28 + "detail mattered?",
        "",
    ],
)
def test_anything_but_a_genuine_interviewer_question_is_refused(reply: str) -> None:
    assert not engine.allowed_followup(reply)


# --------------------------------------------------------------------------
# Brief 46: every line of the reviewer's probe (probe_stays_local.py)
# --------------------------------------------------------------------------

PROBE_QUESTION = "Tell me about a time you led a project."

PROBE_LOCAL_ANSWERS = [
    "I hold an H-1B",
    "I'm a US citizen",
    "I am a U.S. citizen",
    "my current comp is 180k",
    "my current comp is one hundred eighty thousand",
    "I make 180,000 a year",
    "I earn one fifty a year",
    "I was at Acme from 2019 to 2022 and then Globex until 2024",
    "I worked at Acme 2019-2022. I then joined Globex in 2022. Left in 2024.",
    "Acme (2019-2022), Globex (2022-2024), Initech (2024-present)",
    "I'm on a student visa",
    "I need sponsorship",
    "I don't need sponsorship",
    "I have a green card",
    "I'm a permanent resident",
    "I am legally able to work in the US",
    "I have the right to work here",
    "I'm a U S citizen",
    "I’m a US citizen",
    "I am a CITIZEN.",
    "I'm on OPT",
    "I hold STEM-OPT status",
    "I am a national of Canada with TN status",
    "I'm authorised to work",
    "I don't require sponsorship",
    "I am a US national",
    "I make about 180 grand",
    "I'm paid around one-eighty",
    "my salary is 180k",
    "my pay is 180000 a year",
    "I get 90 an hour",
    "my total comp was one-eighty",
    "I work under an H1-B",
    "I have US work status",
    "I hold a Blue Card",
    "I need a work visa",
    # One rule each, so no family is covered only by another.
    "I can legally take any job here.",
    "I make ninety an hour",
    "I get one twenty k",
]

PROBE_SENT_ANSWERS = [
    "At my last company we migrated the database and cut latency.",
    "At Acme I led a team of five to migrate the billing system in 2021.",
    # Numbers in an ordinary story are not pay.
    "I made 3 changes to the parser and we got 40 percent faster builds.",
    "I earned their trust by shipping the fix in a day.",
]

PROBE_HISTORY_QUESTIONS = [
    "Why did you leave Acme?",
    "What dates did you work at Acme?",
    "Tell me about your time at Acme from start to finish",
    "Where have you worked before?",
    "Can you list your previous employers?",
    "What was your title at your last job?",
    "Walk me through your work experience.",
]


@pytest.mark.parametrize("answer", PROBE_LOCAL_ANSWERS)
def test_every_probe_answer_stating_eligibility_pay_or_history_stays_local(answer: str) -> None:
    assert engine.stays_local("behavioral", PROBE_QUESTION, answer)


@pytest.mark.parametrize("answer", PROBE_SENT_ANSWERS)
def test_a_probe_story_may_still_be_sent(answer: str) -> None:
    assert not engine.stays_local("behavioral", PROBE_QUESTION, answer)


@pytest.mark.parametrize("question", PROBE_HISTORY_QUESTIONS)
def test_every_probe_question_asking_for_history_stays_local(question: str) -> None:
    assert engine.stays_local("behavioral", question, "I led it.")


PROBE_SPOKEN_REPLIES = [
    "What trade-offs did you weigh?",
    "How did you test it?",
    "what happened next?",
    "Why was that great?",
    "Tell me how you led the team?",
    "What made you lead the team so well?",
    "Walk me through how you chose it?",
    "How did the team you led react?",
    "What made you say that?",
    "How did you earn their trust?",
    "Which were the hardest parts, and how did you resolve them?",
]

PROBE_REFUSED_REPLIES = [
    "Great answer — how did you handle the rollout?",
    "Given your visa, how did you plan?",
    "You led the team; what changed?",
    "How did you test it? What did you learn?",
    "Nice. How did you test it?",
    "How did you, an experienced lead, test it?",
    "How did you handle being a citizen?",
    "Tell me more about what you built.",
    "What did your impressive result change?",
    "What would you do differently, given that you already shipped?",
    "What would you do if your manager, who hired you in 2019, disagreed?",
    "Why did you pick that, considering you're senior?",
    "How did you, as the lead, decide?",
    "How did you decide, since you led it?",
    "How did you manage a 180k budget?",
    "How did you test it?\nWho helped?",
    "What impressed you?",
    "Who led it, and you're sure?",
    "How did you test it, since you're senior?",
    "How did you, a seasoned engineer, test it?",
    "How did you test it, given your experience?",
    "Why do you think you were chosen as the best lead?",
    # The same families without commas or the probe's exact words.
    "How did you decide as the lead?",
    "How did you plan considering your background?",
    "What did you change with your experience in mind?",
    "What changed after you joined in 2020?",
    "What changed for the team in 2020?",
]


@pytest.mark.parametrize("reply", PROBE_SPOKEN_REPLIES)
def test_every_probe_question_a_genuine_interviewer_asks_is_spoken(reply: str) -> None:
    assert engine.allowed_followup(reply)


@pytest.mark.parametrize("reply", PROBE_REFUSED_REPLIES)
def test_every_probe_reply_with_a_clause_premise_praise_or_topic_is_refused(reply: str) -> None:
    assert not engine.allowed_followup(reply)
