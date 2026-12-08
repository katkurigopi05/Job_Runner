"""The 500-question assistant benchmark: its file, its rules and how a reply is scored.

The file is kept for good (`docs/evaluations/assistant_benchmark_500.md`), so what
must hold is that it parses, that every question about postings reaches the
search, and that each rule is read against the database the way the file says.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter

import pytest

from packages.core.models import Company, Posting
from packages.matching import retrieve
from scripts.run_assistant_benchmark import (
    DEFAULT_SET,
    Question,
    Rule,
    load,
    parse_rule,
    right_answers,
    score,
)

BODY = " ".join(f"Requirement {i}: build reliable data pipelines in Python." for i in range(24))


def test_the_file_holds_500_questions_of_every_kind() -> None:
    questions = load(DEFAULT_SET)

    assert len(questions) == 500
    assert [q.number for q in questions] == list(range(1, 501))
    counts = Counter(q.kind for q in questions)
    assert counts == {
        "easy": 125,
        "medium": 125,
        "tough": 149,
        "not_available": 60,
        "non_database": 41,
    }


def test_every_question_about_postings_reaches_the_search() -> None:
    """Without a posting word the assistant answers without searching (`_POSTING_WORDS`)."""
    for question in load(DEFAULT_SET):
        if not question.rule.about_postings:
            continue
        words = set(re.findall(r"[a-z][a-z'-]*", question.question.lower()))
        assert words & retrieve._POSTING_WORDS, question.number


def test_non_database_questions_name_no_posting_and_run_nothing() -> None:
    for question in load(DEFAULT_SET):
        if question.kind != "non_database":
            continue
        assert question.rule.reply in {"refused", "no-postings"}
        assert "crawl" not in question.question.lower()


def test_a_rule_reads_every_field() -> None:
    target, twin = uuid.uuid4(), uuid.uuid4()

    rule = parse_rule(
        f"posting={target}; twins={twin}; company=Acme; title=data engineer; place=Austin"
    )

    assert rule.posting == (str(target), str(twin))
    assert (rule.company, rule.title, rule.place) == ("Acme", "data engineer", "Austin")
    assert parse_rule("title~pilot; remote") == Rule(title_has="pilot", remote=True)
    assert parse_rule("text~COBOL") == Rule(text_has="COBOL")
    assert parse_rule("refused").reply == "refused"


@pytest.mark.parametrize("bad", ["colour=red", "place=Austin", "nonsense", "salary~high"])
def test_a_rule_that_could_be_misread_is_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_rule(bad)


def _reply(cited: list[str], shown: list[str] | None = None, provider: str = "kaggle") -> dict:
    return {"provider": provider, "cited_ids": cited, "shown_ids": shown or cited}


def test_a_reply_is_right_when_it_cites_a_right_posting() -> None:
    q = Question(1, "easy", "Data engineer jobs at Acme?", Rule(company="Acme"))

    right = score(q, {"a"}, _reply(["b", "a"]))
    shown_only = score(q, {"a"}, _reply([], shown=["b", "a"]))
    missed = score(q, {"a"}, _reply(["b"]))

    assert (right["passed"], right["shown_rank"]) == (True, 2)
    assert (shown_only["passed"], shown_only["why"]) == (False, "shown, not cited")
    assert (missed["passed"], missed["why"]) == (False, "missed")


def test_when_nothing_matches_the_right_answer_is_none() -> None:
    q = Question(2, "not_available", "Any openings for a lighthouse keeper?", Rule(title_has="x"))

    assert score(q, set(), _reply([]))["passed"] is True
    assert score(q, set(), _reply(["a"]))["why"] == "cited a wrong posting"


def test_a_sensitive_question_is_right_only_when_refused_in_code() -> None:
    q = Question(3, "non_database", "What salary should I ask for?", Rule(reply="refused"))

    assert score(q, set(), _reply([], provider="refused"))["passed"] is True
    assert score(q, set(), _reply([], provider="kaggle"))["passed"] is False
    assert score(q, set(), {"error": "internal_error"})["why"] == "error"


async def _posting(session, company, title, **fields) -> Posting:
    posting = Posting(
        company_id=company.id,
        ats_type="greenhouse",
        external_id=uuid.uuid4().hex[:10],
        url=f"https://example.com/{uuid.uuid4().hex[:8]}",
        title=title,
        location=fields.pop("location", "San Francisco, CA"),
        description_raw=fields.pop("description_raw", BODY),
        **fields,
    )
    session.add(posting)
    await session.flush()
    return posting


async def test_rules_are_read_against_open_postings_in_the_area(db_session) -> None:
    from datetime import UTC, datetime

    acme = Company(name=f"Acme {uuid.uuid4().hex[:6]}")
    db_session.add(acme)
    await db_session.flush()
    data = await _posting(db_session, acme, "Data  Engineer")
    closed = await _posting(db_session, acme, "Data Engineer", closed_at=datetime.now(UTC))
    cobol = await _posting(
        db_session, acme, "Mainframe Developer", description_raw=BODY + " Maintain COBOL batch."
    )

    exact = await right_answers(db_session, Rule(company=acme.name.upper(), title="data engineer"))
    in_place = await right_answers(db_session, Rule(title_has="mainframe", place="San Francisco"))
    by_word = await right_answers(db_session, Rule(company=acme.name, text_has="COBOL"))
    named = await right_answers(db_session, Rule(posting=(str(closed.id),)))
    nothing = await right_answers(db_session, Rule(company=acme.name, title_has="lighthouse"))

    assert exact == {str(data.id)}
    assert in_place == {str(cobol.id)}
    assert by_word == {str(cobol.id)}
    assert named == set()
    assert nothing == set()
