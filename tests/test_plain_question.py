"""One stored work-authorization answer, and the many ways employers ask for it.

A plain question takes the stored answer. Anything asked another way round is left
for the owner, whose wording no list of negative words could keep up with.
"""

from __future__ import annotations

import uuid

import pytest

from packages.ats.answers import build_answers
from packages.ats.base import Question, QuestionKind
from packages.ats.screen import screen
from packages.core.models import Candidate, Profile

STATED = "Authorized to work in the United States"

PLAIN = (
    "Are you authorized to work in the United States?",
    "Do you have the legal right to work in the country in which you are applying?",
    "Are you authorized to work at this location?",
    "If hired, will you now or in the future require sponsorship (H-1B, TN, OPT, etc.)?",
    "Do you require sponsorship at this time or in the future?",
    "Are you currently legally authorized to work in the US for any employer?",
    "Can you legally work in the country in which this job is located?",
    "Are you legally authorized to work in the United States? (Yes/No)",
    "Are you legally authorized to work in the U.S.?*",
    "Work authorization status",
    "Please describe your current work authorization",
    "Do you require visa sponsorship? Yes or No",
    "Will you now or in the future require sponsorship for employment visa status (e.g. H-1B)?",
    "Will you now, or in the future, require sponsorship?",
    "Do you now, or will you in the future, require visa sponsorship?",
    "Will you require sponsorship now or at any time in the future?",
    "Do you currently or will you in the future require visa sponsorship?",
    "Will you need sponsorship currently or in the future?",
    "Visa sponsorship (required)",
)
ASKED_ANOTHER_WAY = (
    "Do you require a work permit to work in the United States?",
    "Do you need work authorization to work in the US?",
    "Do you currently require immigration support to work legally in the US?",
    "Will you need an extension of your work authorization in the future?",
    "Will you require employer support to remain legally employed?",
    "Are you legally barred from working at this location?",
    "Will you NOT require sponsorship to work in this city?",
    "Yes, no sponsorship required",
    "Work permit: 不要",
    "Do you require sponsorship at this time?",
    "When can you legally start work?",
    "Is your work authorization related to your current employer?",
    "Will you NOT require sponsorship?",
    "Can you work without sponsorship?",
    "Will you need no sponsorship?",
    "Won’t you require sponsorship?",
    "I do not require sponsorship",
    "Are you unable to work legally?",
    "I cannot work legally in the US",
    "I can't legally work in the US",
    "Are you ineligible to work legally in the US?",
    "Are you legally barred from working in the US?",
    "Are you legally prohibited from working here?",
    "Are you non-authorized to work legally?",
    "Is your work authorization expired?",
    "Do you have work authorization other than a student visa?",
    "Do you have work authorization that excludes sponsorship?",
    "Would you decline a role lacking visa sponsorship?",
    "Do you refuse visa sponsorship?",
    "Can you work in the US independent of visa sponsorship?",
    "Are you authorized to work in the US absent sponsorship?",
    "Are you free of any need for visa sponsorship?",
    "Are you exempt from needing a visa?",
    "Is a visa unnecessary for you to work here?",
    "Neither I nor my spouse requires sponsorship",
    "Is your visa status temporary?",
    "Will you require sponsorship now?",
    "Do you currently need visa sponsorship?",
    "Will you require sponsorship in the future?",
    "Are you legally authorized to work in Canada?",
)


def _candidate() -> Candidate:
    return Candidate(name="Ada Lovelace", email="ada@example.com")


def _profile(**fields: object) -> Profile:
    values = {
        "work_auth": STATED,
        "salary_expectation": "$180,000",
        "location": "Austin, TX",
        "answers_kv_json": {},
    }
    return Profile(id=uuid.uuid4(), label="test", **{**values, **fields})


def _filled(label: str, *, help_text: str | None = None, **fields: object) -> object:
    question = Question(key="q", label=label, kind=QuestionKind.TEXT, help_text=help_text)
    return build_answers([question], _candidate(), _profile(**fields)).get("q")


def _stops(label: str) -> bool:
    question = Question(key="q", label=label, kind=QuestionKind.TEXT)
    return bool(screen([question], _profile(needs_sponsorship=False)).knock_outs)


@pytest.mark.parametrize("label", PLAIN)
def test_a_plain_question_takes_the_stored_answer_word_for_word(label: str) -> None:
    assert _filled(label) == STATED
    assert not _stops(label)


@pytest.mark.parametrize("label", ASKED_ANOTHER_WAY)
def test_a_question_asked_another_way_is_left_for_the_owner(label: str) -> None:
    assert _filled(label) is None
    assert _stops(label)


@pytest.mark.parametrize("stored", ["Yes", "Yes.", "Y", "Yes, I am authorized"])
def test_a_yes_to_authorization_never_answers_sponsorship(stored: str) -> None:
    assert _filled("Are you legally authorized to work?", work_auth=stored) == stored
    assert _filled("Will you require sponsorship?", work_auth=stored) is None


def test_help_text_that_turns_the_answer_round_stops_it() -> None:
    label = "Will you require sponsorship?"
    assert _filled(label, help_text="Answer Yes if you do NOT require it") is None
    assert _filled("Work authorization", help_text="Do you need a permit?") is None
    assert _filled(label, help_text="We sponsor some roles") == STATED


@pytest.mark.parametrize(
    ("label", "filled"),
    [
        ("Desired salary (enter numbers only, no commas)", "$180,000"),
        ("What are your salary expectations? If not sure, give a range", "$180,000"),
        ("Expected compensation for the first 12 months", "$180,000"),
        ("Salary expectation per hour", None),
        ("What monthly salary do you expect?", None),
        ("City, State (do not abbreviate)", "Austin, TX"),
    ],
)
def test_pay_and_place_stop_only_for_another_pay_period(label: str, filled: str | None) -> None:
    assert _filled(label) == filled


@pytest.mark.parametrize(
    "label",
    [
        "Pronouns (will not affect your application)",
        "Anything else? If not, leave blank",
        "Are you at least 18 years old?",
        "Have you ever worked for Acme? (Yes/No)",
    ],
)
def test_a_question_no_stored_answer_is_for_does_not_stop_the_form(label: str) -> None:
    assert not _stops(label)
