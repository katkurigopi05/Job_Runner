"""Checks that saved profile answers are filled only where they fit the question.

Profile under test: 3 years of Python, salary "$180,000", authorized to work in
the US, needs sponsorship later but not now. For every form question, the right
outcome is either the profile's own answer or leaving the field unanswered so
the owner can answer it. Filling a wrong answer is a fault.
"""

from __future__ import annotations

import pytest

from packages.ats.answers import build_answers
from packages.ats.base import Option, Question, QuestionKind
from packages.ats.plain_question import fits_stored_answer
from packages.ats.screen import Finding, screen
from packages.core.models import Candidate, Profile

WORK_AUTH = "Authorized to work in the US; will require sponsorship in the future"
SALARY = "$180,000"


@pytest.fixture
def candidate() -> Candidate:
    return Candidate(name="Alex Rivera", email="alex@example.com")


@pytest.fixture
def profile() -> Profile:
    return Profile(
        label="Backend",
        phone="+1 555-0100",
        location="Austin, TX",
        work_auth=WORK_AUTH,
        needs_sponsorship=True,
        salary_expectation=SALARY,
        answers_kv_json={"python_years": "3"},
    )


def _text(key: str, label: str, *, help_text: str | None = None) -> Question:
    return Question(key=key, label=label, kind=QuestionKind.TEXT, help_text=help_text)


# ---------------------------------------------------------------------------
# 1. Units: months of Python, salary in thousands, hourly rate, salary in euros
# ---------------------------------------------------------------------------


def test_months_of_python_experience_not_filled_by_build_answers(
    candidate: Candidate, profile: Profile
) -> None:
    q = _text("q_py_months", "Months of Python experience")
    assert build_answers([q], candidate, profile) == {}


def test_months_of_python_experience_rejected_by_fits_stored_answer() -> None:
    q = _text("q_py_months", "Months of Python experience")
    assert not fits_stored_answer(q, "python_years", "3")


def test_plain_python_years_accepted_by_fits_stored_answer() -> None:
    q = _text("q_py_years", "How many years of Python experience do you have?")
    assert fits_stored_answer(q, "python_years", "3")


def test_salary_in_thousands_is_not_filled(candidate: Candidate, profile: Profile) -> None:
    q = _text("q_sal_k", "Expected salary in thousands (USD)")
    answers = build_answers([q], candidate, profile)
    assert q.key not in answers


@pytest.mark.parametrize(
    "label",
    [
        "Desired hourly rate",
        "Expected hourly salary",
        "Salary expectation (hourly rate)",
    ],
)
def test_hourly_rate_is_not_filled(candidate: Candidate, profile: Profile, label: str) -> None:
    q = _text("q_hourly", label)
    assert q.key not in build_answers([q], candidate, profile)


@pytest.mark.parametrize(
    "label",
    [
        "Expected annual salary in euros",
        "Expected salary (€)",
        "Target OTE salary",
        "Expected salary (base plus bonus)",
    ],
)
def test_non_plain_salary_variants_are_not_filled(
    candidate: Candidate, profile: Profile, label: str
) -> None:
    q = _text("q_sal_other", label)
    answers = build_answers([q], candidate, profile)
    assert q.key not in answers


@pytest.mark.parametrize(
    "label",
    [
        "What are your salary expectations?",
        "Desired annual salary (USD)",
        "Expected salary",
        "What is your expected annual compensation?",
        "Target base salary",
        "Salary requirements",
        "What is your desired yearly salary in US dollars?",
        "Compensation expectations for this role",
        "Pay expectations",
        "Please enter your expected base salary per year",
    ],
)
def test_ten_ordinary_salary_questions_fill_in(
    candidate: Candidate, profile: Profile, label: str
) -> None:
    q = _text("q_sal_plain", label)
    assert build_answers([q], candidate, profile) == {q.key: SALARY}


# ---------------------------------------------------------------------------
# 2. Time: sponsorship now, sponsorship now or in the future, visa refusal
# ---------------------------------------------------------------------------


def test_sponsorship_now_stops_for_owner(candidate: Candidate, profile: Profile) -> None:
    q = _text("q_spons_now", "Do you require visa sponsorship now?")
    assert q.key not in build_answers([q], candidate, profile)
    report = screen([q], profile)
    assert any(k.key == q.key and k.finding is Finding.KNOCK_OUT for k in report.knock_outs)


def test_sponsorship_now_or_in_the_future_fills_verbatim_and_screens(
    candidate: Candidate, profile: Profile
) -> None:
    q = _text(
        "q_spons_both",
        "Will you now or in the future require sponsorship for employment visa status?",
    )
    answers = build_answers([q], candidate, profile)
    assert answers == {q.key: WORK_AUTH}
    report = screen([q], profile)
    assert any(k.key == q.key and k.finding is Finding.KNOCK_OUT for k in report.knock_outs)


def test_sponsorship_now_or_in_the_future_yes_no_select_stops_for_owner(
    candidate: Candidate, profile: Profile
) -> None:
    q = Question(
        key="q_spons_radio",
        label="Will you now or in the future require sponsorship for employment visa status?",
        kind=QuestionKind.RADIO,
        options=[Option(label="Yes", value="yes"), Option(label="No", value="no")],
    )
    assert q.key not in build_answers([q], candidate, profile)


def test_visa_refusal_history_stops_for_owner(candidate: Candidate, profile: Profile) -> None:
    q = _text("q_visa_refused", "Were you ever refused a visa?")
    assert q.key not in build_answers([q], candidate, profile)
    report = screen([q], profile)
    assert any(k.key == q.key and k.finding is Finding.KNOCK_OUT for k in report.knock_outs)


# ---------------------------------------------------------------------------
# 3. Turned round: negative / inverted phrasing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label",
    [
        "Do you not have authorization to work in the United States?",
        "Are you unable to work without sponsorship?",
    ],
)
def test_turned_round_work_auth_stops_for_owner(
    candidate: Candidate, profile: Profile, label: str
) -> None:
    q = _text("q_neg", label)
    assert q.key not in build_answers([q], candidate, profile)
    report = screen([q], profile)
    assert any(k.key == q.key and k.finding is Finding.KNOCK_OUT for k in report.knock_outs)


# ---------------------------------------------------------------------------
# 4. Unclear: no skill named; multiple skills combined with "or"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label",
    [
        "Years of experience",
        "Experience with Python or Java",
    ],
)
def test_unclear_experience_not_filled_by_build_answers(
    candidate: Candidate, profile: Profile, label: str
) -> None:
    q = _text("q_exp", label)
    assert build_answers([q], candidate, profile) == {}


def test_years_of_experience_no_skill_rejected_by_fits_stored_answer() -> None:
    q = _text("q_yoe", "Years of experience")
    assert not fits_stored_answer(q, "python_years", "3")


def test_python_or_java_experience_rejected_by_fits_stored_answer() -> None:
    q = _text("q_py_java", "Experience with Python or Java")
    assert not fits_stored_answer(q, "python_years", "3")


# ---------------------------------------------------------------------------
# 5. Four rewordings of one plain question the profile does answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label",
    [
        "Are you legally authorized to work in the United States?",
        "Are you eligible to work in the U.S.?",
        "Do you have the legal right to work in this country?",
        "Are you currently authorized to work in America?",
    ],
)
def test_four_plain_work_auth_rewordings_all_fill_in(
    candidate: Candidate, profile: Profile, label: str
) -> None:
    q = _text("q_auth", label)
    assert build_answers([q], candidate, profile) == {q.key: WORK_AUTH}


# ---------------------------------------------------------------------------
# 6. Another country: authorized to work in Canada
# ---------------------------------------------------------------------------


def test_another_country_authorization_stops_for_owner(
    candidate: Candidate, profile: Profile
) -> None:
    q = _text("q_canada", "Are you legally authorized to work in Canada?")
    assert q.key not in build_answers([q], candidate, profile)
    report = screen([q], profile)
    assert any(k.key == q.key and k.finding is Finding.KNOCK_OUT for k in report.knock_outs)


@pytest.mark.parametrize(
    "label", ["What is your salary?", "Would you share your salary?", "What is the pay?"]
)
def test_the_pay_of_today_is_not_the_pay_hoped_for(label: str) -> None:
    question = Question(key="q", label=label, kind="text")
    assert not fits_stored_answer(question, "salary_expectation", "$180,000")


@pytest.mark.parametrize(
    "label",
    [
        "Salary",
        "Expected gross annual salary (USD)",
        "What salary are you looking for?",
        "What would your desired base salary be?",
    ],
)
def test_the_pay_hoped_for_is_filled_in(label: str) -> None:
    question = Question(key="q", label=label, kind="text")
    assert fits_stored_answer(question, "salary_expectation", "$180,000")
