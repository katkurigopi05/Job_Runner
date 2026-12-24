"""True words tied together untruly (`packages/tailor/links.py`)."""

from __future__ import annotations

import pytest

from packages.tailor.guard import SourceCorpus
from packages.tailor.links import broken
from packages.tailor.repair import instruction
from packages.tailor.rewrite import judge

ARCHIVED = "Copied refund events to the billing queue and sent order events into an archive table."
REORDERED = "Copied refund events into an archive table and sent order events to the billing queue."
LINE = "Sent order events to the billing queue and copied refund events into an archive table."


@pytest.mark.parametrize(
    ("line", "candidate"),
    [
        (LINE, ARCHIVED),
        (
            "Checked mobile logs for crashes and server logs for timeouts.",
            "Checked server logs for crashes and mobile logs for timeouts.",
        ),
        (
            "Cleaned the names before the merge and the dates after the merge.",
            "Cleaned the dates before the merge and the names after the merge.",
        ),
    ],
)
def test_two_pairs_of_one_line_may_not_trade_halves(line: str, candidate: str) -> None:
    assert broken(line, candidate, [line])


@pytest.mark.parametrize(
    ("line", "candidate"),
    [
        (LINE, REORDERED),
        (LINE, "Sent order events to the billing queue."),
        (
            "Checked mobile logs for crashes and server logs for timeouts.",
            "Checked server logs for timeouts and mobile logs for crashes.",
        ),
        # What ends a list is said of all of it.
        (
            "Built exports, dashboards and alerts for 12 teams.",
            "Built alerts, dashboards and exports for 12 teams.",
        ),
        ("Moved the files from disk to a bucket.", "Moved the files to a bucket from disk."),
        (
            "Moved the files to a bucket and logged each run with a script.",
            "With a script, logged each run and moved the files to a bucket.",
        ),
    ],
)
def test_another_order_with_every_pair_kept_is_fine(line: str, candidate: str) -> None:
    assert broken(line, candidate, [line]) == ()


def test_a_word_traded_for_another_lines_word_is_that_lines_fact() -> None:
    line = "Request batching cut the export time by 14 minutes."
    other = "Request caching cut the export size by 9 megabytes."

    found = broken(line, "Request caching cut the export time by 14 minutes.", [line, other])

    assert found and "'caching'" in found[0] and "'batching'" in found[0]
    # The same trade with no other line to have taken it from is a rewording,
    # which `scope` reads.
    assert broken(line, "Request grouping cut the export time by 14 minutes.", [line, other]) == ()


def test_another_verb_for_the_same_action_is_not_taken_from_a_line() -> None:
    line = "Built the export screen for the returns desk."
    other = "Developed the import screen for the stock desk."

    assert broken(line, "Developed the export screen for the returns desk.", [line, other]) == ()


def test_a_figure_stays_with_what_it_counts() -> None:
    line = "Wrote 14 export jobs and reviewed the alert rules."

    assert broken(line, "Wrote export jobs and reviewed 14 alert rules.", [line])
    assert broken(line, "Reviewed the alert rules and wrote 14 export jobs.", [line]) == ()


@pytest.mark.parametrize(
    ("said", "candidate", "kept"),
    [
        ("up to 90", "90", False),
        ("about 90", "90", False),
        ("90", "over 90", False),
        ("over 90", "90+", True),
        ("about 90", "roughly 90", True),
        ("$90", "$90", True),
    ],
)
def test_a_figure_keeps_its_about_or_up_to(said: str, candidate: str, kept: bool) -> None:
    line = "Handled {} open requests in the queue."

    found = broken(line.format(said), line.format(candidate), [])

    assert (found == ()) is kept


def test_the_guard_refuses_it_and_the_guard_off_marks_it() -> None:
    corpus = SourceCorpus.from_texts(LINE)

    refused, _ = judge(LINE, ARCHIVED, corpus, fabrication_guard=True)
    kept, marks = judge(LINE, ARCHIVED, corpus, fabrication_guard=False)

    assert refused and kept is None and marks
    assert instruction(refused)


@pytest.mark.parametrize(
    ("line", "candidate", "told"),
    [
        ("Handled up to 90 requests.", "Handled 90 requests.", "Write 'up to' before '90'"),
        ("Handled 90 requests.", "Handled over 90 requests.", "Write '90' without 'over'"),
        (
            "Wrote 14 export jobs and reviewed the alert rules.",
            "Wrote export jobs and reviewed 14 alert rules.",
            "Keep '14' with the thing it counts",
        ),
    ],
)
def test_a_second_try_is_told_what_to_put_back(line: str, candidate: str, told: str) -> None:
    assert (instruction(broken(line, candidate, [line])[0]) or "").startswith(told)
