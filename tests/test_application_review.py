"""What counts as a change to a job's text, between the approval and the send."""

import pytest

from packages.core.application_review import job_text_fingerprint

TITLE = "Data Engineer"
PLACE = "Oakland, CA"
BODY = """About the job
{counter}
You will build pipelines in Python.
Requirements: 3 years of SQL.
Pay: $120,000 - $140,000 a year"""


def _body(counter: str) -> str:
    return BODY.format(counter=counter)


def _same(before: str, after: str) -> bool:
    return job_text_fingerprint(TITLE, PLACE, before) == job_text_fingerprint(TITLE, PLACE, after)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Posted 3 days ago", "Posted 4 days ago"),
        ("Posted today", "Posted yesterday"),
        ("Posted yesterday", "Posted 2 days ago"),
        ("Just posted", "Posted 30+ days ago"),
        ("Reposted: an hour ago", "Reposted: 2 hours ago"),
        ("This job was posted 3 days ago.", "This job was posted 1 week ago."),
        ("23 hours ago", "1 day ago"),
        ("127 applicants", "1,204 applicants"),
        ("Over 100 applicants", "Over 200 applicants"),
        ("Be the first to apply", "1 applicant"),
        ("Be among the first 25 applicants", "26 applicants"),
        ("Applicants: 12", "Applicants: 13"),
        ("12 people have applied", "13 people have applied"),
        ("40 applications received", "41 applications received"),
        ("980 views", "1.1k views"),
        ("Viewed 12 times", "Viewed 13 times"),
        ("4 people are viewing this job", "7 people are viewing this job"),
        ("Closes in 5 days", "Closes in 4 days"),
        ("5 days left to apply", "4 days left to apply"),
        ("Posted 3 days ago · 127 applicants", "Posted 4 days ago · 131 applicants"),
        ("Remote | 12 views | Full-time", "Remote | 13 views | Full-time"),
        ("(Posted 3 days ago, 9 applicants)", "(Posted 4 days ago, 11 applicants)"),
        ("Join us. Posted 3 days ago.", "Join us. Posted 4 days ago."),
        # Shown on one load and not on the other.
        ("Remote · 1 applicant", "Remote"),
    ],
)
def test_a_counter_going_up_is_not_a_change(before: str, after: str) -> None:
    assert _same(_body(before), _body(after))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("3 years of SQL", "5 years of SQL"),
        ("$120,000 - $140,000", "$90,000 - $110,000"),
        ("in Python", "in Scala"),
        ("Pay: ", "Bonus and pay: "),
    ],
)
def test_a_changed_requirement_pay_or_duty_is_a_change(before: str, after: str) -> None:
    body = _body("Posted 3 days ago")
    assert before in body
    assert not _same(body, body.replace(before, after))


def test_a_changed_title_or_place_is_a_change() -> None:
    body = _body("Posted 3 days ago")
    approved = job_text_fingerprint(TITLE, PLACE, body)
    assert approved != job_text_fingerprint("Senior Data Engineer", PLACE, body)
    assert approved != job_text_fingerprint(TITLE, "Austin, TX", body)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Screen 50 applicants a week", "Screen 127 applicants a week"),
        ("Grow the blog to 10,000 views", "Grow the blog to 90,000 views"),
        ("Reconcile payments posted 30 days ago", "Reconcile payments posted 60 days ago"),
        ("Graduated less than 2 years ago", "Graduated less than 4 years ago"),
        ("Close the books in 5 days", "Close the books in 2 days"),
        ("Support 10 applications", "Support 40 applications"),
        ("10 applications", "40 applications"),
    ],
)
def test_a_number_inside_a_duty_or_requirement_is_not_a_counter(before: str, after: str) -> None:
    """The same words as a counter, saying what the job is."""
    assert not _same(_body(before), _body(after))
