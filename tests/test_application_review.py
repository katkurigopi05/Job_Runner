"""What counts as a change to a job's text, between the approval and the send."""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from packages.core import job_text
from packages.core.application_review import job_text_fingerprint
from packages.core.job_text import closing_times, same_closing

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
        ("98 people clicked apply", "99 people clicked apply"),
        ("Over 100 people clicked “Apply”", "Over 200 people clicked “Apply”"),
        ("98 people have clicked on Apply now", "120 people have clicked on Apply now"),
        ("98 people clicked the Apply button", "99 people clicked the Apply button"),
        (
            "98 people clicked on the “Apply now” button",
            "9 people clicked on the “Apply now” button",
        ),
        ("12 applied in the last 24 hours", "15 applied in the last 24 hours"),
        ("7 people saved this job", "9 people saved this job"),
        ("8 candidates started an application today", "9 candidates started an application today"),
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
        ("Drive 100 clicks a week", "Drive 900 clicks a week"),
        ("Teach 10 people to apply SQL", "Teach 90 people to apply SQL"),
    ],
)
def test_a_number_inside_a_duty_or_requirement_is_not_a_counter(before: str, after: str) -> None:
    """The same words as a counter, saying what the job is."""
    assert not _same(_body(before), _body(after))


NOW = datetime(2026, 12, 25, 9, tzinfo=UTC)


def _same_closing(before: str, after: str, passed: timedelta) -> bool:
    return same_closing(closing_times([before], NOW), closing_times([after], NOW + passed))


@pytest.mark.parametrize(
    ("before", "after", "passed"),
    [
        ("Closes in 5 days", "Closes in 5 days", timedelta(hours=3)),
        ("Closes in 5 days", "Closes in 4 days", timedelta(minutes=10)),
        ("Closes in 5 days", "Closes in 2 days", timedelta(days=3)),
        ("Applications close in 1 day.", "Applications close in 20 hours.", timedelta(hours=4)),
        ("Closes in 2 weeks", "Closes in 1 week", timedelta(days=7)),
        ("5 days left to apply", "4 days left to apply", timedelta(days=1)),
        ("This job closes in 2 days", "This job closes tomorrow", timedelta(days=1)),
        ("Closes tomorrow", "Closes today", timedelta(hours=20)),
        (
            "Posted 3 days ago, closes in 5 days",
            "Posted 4 days ago, closes in 4 days",
            timedelta(1),
        ),
        ("No deadline here", "Nor here", timedelta(days=9)),
    ],
)
def test_a_deadline_counting_down_is_the_same_deadline(before, after, passed) -> None:
    assert _same_closing(before, after, passed)
    assert _same_closing(before, before, timedelta())


@pytest.mark.parametrize(
    ("before", "after", "passed"),
    [
        ("Applications close in 1 day.", "Applications close in 14 days.", timedelta(hours=1)),
        ("Closes in 5 days", "Closes in 6 days", timedelta(hours=1)),
        ("Closes in 5 days", "Closes in 5 days", timedelta(days=2)),
        ("Closes in 9 days", "Closes in 2 days", timedelta(days=1)),
        ("Closes in 1 week", "Closes in 1 day", timedelta(days=1)),
        ("Closes in 1 day", "Closes in 1 week", timedelta(hours=1)),
        ("Closes in 1 month", "Closes in 2 weeks", timedelta(days=1)),
        ("Closes in 5 days", "Open until filled", timedelta(days=1)),
        ("Open until filled", "Closes in 5 days", timedelta(days=1)),
    ],
)
def test_a_deadline_moved_added_or_removed_is_a_change(before, after, passed) -> None:
    assert not _same_closing(before, after, passed)


def test_the_words_of_a_countdown_are_not_part_of_the_jobs_text() -> None:
    assert _same(_body("This job closes in 5 days"), _body("This job closes tomorrow"))


def test_days_in_a_duty_are_not_a_deadline() -> None:
    assert closing_times(["Close the books in 5 days", "Ship within 3 days"], NOW) == []


LONG = 200_000


def _seconds(read: Callable[[], object]) -> float:
    """The best of three, so a busy machine is not taken for a slow pattern."""

    def once() -> float:
        started = time.perf_counter()
        read()
        return time.perf_counter() - started

    return min(once() for _ in range(3))


@pytest.mark.parametrize("text", ["1" * LONG, "a " * (LONG // 2), "1 " * (LONG // 2), " " * LONG])
@pytest.mark.parametrize("pattern", ["_CLOSING", "_TIME_LEFT"])
def test_a_countdown_pattern_reads_a_very_long_line_quickly(pattern, text) -> None:
    compiled = getattr(job_text, pattern)
    assert _seconds(lambda: list(compiled.finditer(text))) < 0.1
    assert "(?<" not in compiled.pattern


@pytest.mark.parametrize(
    "text",
    ["1" * LONG + " applicants", "a " * (LONG // 2), "9 applicants, " * (LONG // 14), " " * LONG],
)
def test_a_whole_page_is_read_quickly(text) -> None:
    assert _seconds(lambda: closing_times([text], NOW)) < 0.5
    assert _seconds(lambda: job_text.without_counters(text)) < 0.5
