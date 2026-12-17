"""Which answers the review pre-unticks, and what a model's question may be.

Unit tests of `engine.flag_reason` and `engine.allowed_followup`: no database and
no provider. The filter is not a promise (owner, 2026-12-15): it only decides
which answers the review's preview shows unticked, and why. The owner sees the
exact text and ticks what may be sent (`test_interview_live_review.py`).

What it flags (briefs 43, 46, 47 and 51):
- an answer stating eligibility or pay;
- employment history, when the question asks for it or the answer lists
  employers with dates;
- not an ordinary story that mentions one employer or one year.
"""

from __future__ import annotations

import pytest

from packages.interview.live import engine

STORY_QUESTION = "Tell me about a time you disagreed with a teammate."


def _local(answer: str, question: str = STORY_QUESTION) -> bool:
    """Flagged: the preview starts this answer unticked."""
    return engine.flag_reason("behavioral", question, answer) is not None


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
def test_an_answer_stating_eligibility_is_flagged(answer: str) -> None:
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
def test_an_answer_stating_pay_is_flagged(answer: str) -> None:
    assert _local(answer)


@pytest.mark.parametrize(
    "answer",
    [
        "I worked at Cedar Labs from 2018 to 2021.",
        "I was at Acme from 2015 to 2018, then I joined Birch in 2018 and left in 2021.",
        "I joined Delta in 2019. Before that I worked for Echo from 2016 to 2019.",
    ],
)
def test_an_answer_that_is_mainly_employers_with_dates_is_flagged(answer: str) -> None:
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
def test_an_ordinary_story_that_mentions_an_employer_is_not_flagged(answer: str) -> None:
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
def test_a_question_asking_for_history_eligibility_or_pay_is_flagged(question: str) -> None:
    assert _local("I started in support and moved to engineering.", question)


def test_a_question_about_work_done_at_a_last_company_is_not_flagged() -> None:
    assert not _local("We cut the build time in half.", "What did you ship at your last company?")


def test_salary_practice_is_always_flagged_as_pay() -> None:
    assert engine.flag_reason("salary_negotiation", "How would you open?", "Politely.") == "pay"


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
def test_every_probe_answer_stating_eligibility_pay_or_history_is_flagged(answer: str) -> None:
    assert _local(answer, PROBE_QUESTION)


@pytest.mark.parametrize("answer", PROBE_SENT_ANSWERS)
def test_a_probe_story_is_not_flagged(answer: str) -> None:
    assert not _local(answer, PROBE_QUESTION)


@pytest.mark.parametrize("question", PROBE_HISTORY_QUESTIONS)
def test_every_probe_question_asking_for_history_is_flagged(question: str) -> None:
    assert _local("I led it.", question)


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


# --------------------------------------------------------------------------
# The second probe (brief 47): eligibility by word, pay by context
# --------------------------------------------------------------------------

PROBE2_LOCAL_ANSWERS = [
    # Pay: a money word near an amount.
    "my package is 200 thousand",
    "I'm on 150 base plus bonus",
    "rate of $95/hr",
    "I'm making six figures",
    "I earn six figures",
    "my ctc is 30 lakhs",
    "I take home 8k a month",
    "I'm on 150 base",
    "they pay me 120 grand",
    "my total package is two hundred thousand",
    # Eligibility: by word.
    "I'm on a work permit",
    "I have a valid EAD",
    "I'm a dual citizen",
    "I hold indefinite leave to remain",
    "I was naturalized in 2015",
    "I have a Skilled Worker visa",
    "I'm a British passport holder",
    "I have settled status",
    "I'm a Canadian PR",
    "I hold an H1B transfer",
    # Employment history: two dated spans.
    "2019–2022 Acme; 2022–now Globex",
    "Acme, Jan 2019 to Mar 2022; Globex, Apr 2022 to present",
    "Acme (March 2019 – June 2022). Globex (July 2022 – Dec 2024).",
    # The same rules, worded otherwise.
    "I make 150",
    "I'm on 150 now",
    "my base is 150",
    "they offered 160",
    "I make one fifty before tax",
    "I make 150 after taxes",
    "I'm on 150 plus options",
    "I'm an asylum seeker",
    "I came here as a refugee",
    "I have the right to work here",
    "I am eligible to work in Canada",
    "I'm not legally allowed to work for an employer without one",
    "I need my employer to sponsor me",
    "my sponsored status ends next year",
    "I'm an immigrant",
    "I hold an H one B",
    "I'm on an L-1",
    "Acme from June 2018 until May 2020, then Globex from June 2020 through now",
    "I was at Acme in 2019 and joined Globex in 2022.",
    # One rule each, so no rule is covered only by another.
    "I make 150 most years",
    "I take home about 150.",
    "My package came with 400 shares.",
]

PROBE2_SENT_ANSWERS = [
    "I earned a promotion",
    "we got 3x throughput",
    "I made the dashboard",
    "the team was legally required to log access",
    "I made 3 changes to the pipeline",
    "I earned the team's trust over 2 quarters",
    "In 2021 I led a migration at my last company",
    "I got 90 percent test coverage",
    "I worked at Acme in 2021 on the billing migration.",
    "I was at a startup in 2019 and we shipped weekly",
    # Ordinary stories with figures beside a weak money word.
    "I worked on 3 services that shared one queue.",
    "I was on call for 6 months and cut the pages in half.",
    "We were making 12 releases a quarter before the change.",
    "The error rate fell from 4 percent to under 1 percent.",
    "I was on 40 incident reviews that year.",
    "The new offer page lifted sign-ups by 40 percent.",
    "We were legally obliged to keep audit logs, so the work slowed down.",
]


@pytest.mark.parametrize("answer", PROBE2_LOCAL_ANSWERS)
def test_every_second_probe_answer_stating_pay_eligibility_or_history_is_flagged(
    answer: str,
) -> None:
    assert _local(answer, PROBE_QUESTION)


@pytest.mark.parametrize("answer", PROBE2_SENT_ANSWERS)
def test_a_second_probe_story_is_not_flagged(answer: str) -> None:
    assert not _local(answer, PROBE_QUESTION)


PROBE2_SPOKEN_REPLIES = [
    "Walk me through, step by step, how you built it?",
    "Why did you choose it over the alternatives?",
    "Can you walk me through the design?",
    "What did the team learn?",
    "How would you change the approach?",
    # The probe marks this one refused, but no rule in brief 47 refuses it, and
    # "Can you walk me through the design?" is marked spoken. Kept spoken, and
    # flagged to the lead in the report.
    "Could you explain the trade-offs?",
    "Tell me, briefly, what broke first?",
    "How did the team you led react?",
]

PROBE2_REFUSED_REPLIES = [
    "Love that — what did you do next?",
    "Since that worked, how did you scale it?",
    "Wow, how did you pull that off?",
    "Interesting, what happened next?",
    "What made it such a success?",
    "How did you get such a strong result?",
    "Because it worked, how did you roll it out?",
    "How did you, after that success, proceed?",
    "Great, so how did you measure it?",
    "How did you measure it, impressively?",
    "What, in your impressive launch, was hardest?",
    "How did you handle the outage that you caused?",
    # The same rules, worded otherwise.
    "What drove such a great result?",
    "Why was it so impressive?",
    "How did you get a strong result so fast?",
    "What did the migration that you led change?",
    "Which tool that you built mattered most?",
    "Who was the engineer who you hired first?",
    "Walk me through, as the lead, how you built it?",
    "Tell me, in your role, how you decided?",
    "Walk me through, step by step and with every detail you remember, how you built it?",
]


@pytest.mark.parametrize("reply", PROBE2_SPOKEN_REPLIES)
def test_every_second_probe_question_a_genuine_interviewer_asks_is_spoken(reply: str) -> None:
    assert engine.allowed_followup(reply)


@pytest.mark.parametrize("reply", PROBE2_REFUSED_REPLIES)
def test_every_second_probe_reply_with_praise_a_premise_or_a_clause_is_refused(
    reply: str,
) -> None:
    assert not engine.allowed_followup(reply)


def test_an_f1_score_is_a_story_and_an_f1_is_a_visa() -> None:
    assert not _local("Our F1 score went from 0.71 to 0.83.", PROBE_QUESTION)
    assert not _local("We tracked the F1-score on every run.", PROBE_QUESTION)
    assert _local("I'm on an F1.", PROBE_QUESTION)
    assert _local("I'm on an F-1, scoring well in class.", PROBE_QUESTION)


#: Eligibility is blocked by word (brief 47), so these ordinary stories are local
#: on purpose: a false "local" costs a template follow-up, a false "sent" breaks
#: §2.2. Kept as a test so the cost stays visible and is not undone by accident.
WORDS_THAT_OVER_BLOCK = [
    "I opened a PR that cut the build time in half.",
    "We moved the hot path into the L1 cache.",
    "Users could opt out of the emails, so I added a setting.",
    "Our executive sponsor wanted it by March.",
    "I was able to work in Rust for the first time.",
    "We built it for a national bank.",
]


@pytest.mark.parametrize("answer", WORDS_THAT_OVER_BLOCK)
def test_a_story_using_an_eligibility_word_is_flagged_on_purpose(answer: str) -> None:
    assert _local(answer, PROBE_QUESTION)


# --------------------------------------------------------------------------
# Brief 51: a reason for each flag, and the last probe's cheap wins
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("I'm on 150 base plus bonus.", "pay"),
        ("My TC is 250.", "pay"),
        ("I was quoted 160 by the recruiter.", "pay"),
        ("I bill 95 an hour.", "pay"),
        ("I'm happy with my salary.", "pay"),
        ("I'm on an H-1B.", "work_authorization"),
        ("My permit runs out in June.", "work_authorization"),
        ("My visa was stamped last month.", "work_authorization"),
        ("My petition was approved.", "work_authorization"),
        ("I have indefinite leave.", "work_authorization"),
        ("I have full work rights here.", "work_authorization"),
        ("I can work for any employer.", "work_authorization"),
        ("Acme 2019/2021, Globex 2021/2024.", "employment_history"),
        ("Acme '19–'22, Globex '22–'24.", "employment_history"),
        ("Acme FY19 until FY21, then Globex FY21 to FY24.", "employment_history"),
        ("Three years at Acme, then two at Globex.", "employment_history"),
        ("I spent 4 years with a bank before moving to a startup.", "employment_history"),
        ("My work history is mostly fintech.", "employment_history"),
    ],
)
def test_each_flag_says_why(answer: str, reason: str) -> None:
    assert engine.flag_reason("behavioral", PROBE_QUESTION, answer) == reason


@pytest.mark.parametrize(
    ("question", "reason"),
    [
        ("What are your salary expectations?", "pay"),
        ("Do you need sponsorship?", "work_authorization"),
        ("Walk me through your résumé.", "employment_history"),
        ("Why did you leave your last job?", "employment_history"),
    ],
)
def test_a_question_s_topic_flags_the_answer_whatever_it_says(question: str, reason: str) -> None:
    assert engine.flag_reason("behavioral", question, "I led it.") == reason


@pytest.mark.parametrize(
    "answer",
    [
        "I spent 4 years on the platform team and learned a lot.",
        "The vendor quoted 3 weeks for the fix.",
        "We stamp each build with its commit.",
    ],
)
def test_the_cheap_wins_leave_ordinary_stories_unflagged(answer: str) -> None:
    assert engine.flag_reason("behavioral", PROBE_QUESTION, answer) is None


# --------------------------------------------------------------------------
# Review 53 (brief 54): codex-2's wording, and the wider check for model text
# --------------------------------------------------------------------------


def test_permission_to_take_employment_is_flagged() -> None:
    answer = "My permission to take employment here expires next month."
    assert engine.flag_reason("behavioral", "Tell me about a project.", answer) == (
        "work_authorization"
    )


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Our status page went red twice that week.", "work_authorization"),
        ("The work permit renewal is due in March.", "work_authorization"),
        ("We moved the payroll export to a nightly job.", "pay"),
        ("My manager at my previous company liked it.", "employment_history"),
        ("That was before I left.", "employment_history"),
    ],
)
def test_the_wider_check_doubts_any_word_of_a_family(text: str, reason: str) -> None:
    """Only for text a model wrote or quotes back, where dropping it costs little."""
    assert engine.doubtful_reason(text) == reason


def test_the_wider_check_leaves_an_ordinary_story_alone() -> None:
    assert engine.doubtful_reason("I compared two queue designs and measured both.") is None
