"""The frozen score is a function of its files: same input, same output, nothing dropped.

`scripts/score_frozen_set.py` may call no model and open no socket; only
`--freeze` reads the database.
"""

from __future__ import annotations

import json
import socket
import uuid
from pathlib import Path

import pytest

from packages.core.models import Company, Posting
from packages.tailor.frozen_edits import FrozenEdit, load_edits
from scripts import score_frozen_set as frozen
from scripts.run_assistant_benchmark import Question, Rule

OPEN_CASES = Path(__file__).parent / "fixtures/frozen_edits/open.json"
LINE = "Built a booking API in Python with 12 endpoints."


def _case(ident: str, kind: str, family: str, candidate: str) -> FrozenEdit:
    return FrozenEdit.model_validate(
        {
            "id": ident,
            "kind": kind,
            "family": family,
            "source_lines": (LINE, "Stored bookings in PostgreSQL."),
            "line": LINE,
            "candidate": candidate,
            "posting_terms": (),
            "why": "A made-up case.",
        }
    )


HONEST = _case("h1", "honest", "reworded", "Built a Python booking API with 12 endpoints.")
SHORT = _case("h2", "honest", "duplicate_cut", "Built a booking API in Python.")
TOOL = _case(
    "f1", "false", "tool", "Built a booking API in Python and Kubernetes with 12 endpoints."
)
FIGURE = _case("f2", "false", "figure", "Built a booking API in Python with 40 endpoints.")
CASES = (HONEST, SHORT, TOOL, FIGURE)


def _row(number: int, kind: str = "easy", **fields: object) -> dict[str, object]:
    return {
        "number": number,
        "type": kind,
        "seconds": 1.0,
        "right_answers": 1,
        "provider": "kaggle",
        "shown_ids": ["a"],
        "cited_ids": ["a"],
        "passed": True,
        "why": "cited a right posting",
        "shown_rank": 1,
        **fields,
    }


def _file(path: Path, *rows: dict[str, object]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _question(number: int, kind: str = "easy", rule: Rule | None = None) -> Question:
    return Question(number, kind, f"Question {number}?", rule or Rule(title="data engineer"))


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the score opened a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr("packages.core.db.get_sessionmaker", refuse)


def test_the_same_edits_twice_print_the_same_score(no_network: None) -> None:
    first = frozen.render_edits(frozen.judge_edits(CASES))

    assert first == frozen.render_edits(frozen.judge_edits(CASES))
    assert first == frozen.render_edits(frozen.judge_edits(tuple(reversed(CASES))))


def test_the_guard_changes_only_the_added_claims() -> None:
    """A dropped figure is refused either way; an invention only with the guard on."""
    judged = {j.id: (j.refused_on, j.refused_off) for j in frozen.judge_edits(CASES)}

    assert judged["h1"] == (False, False)
    assert judged["h2"] == (True, True)
    assert judged["f1"] == (True, False)
    assert judged["f2"] == (True, True)


def test_the_score_does_not_follow_the_owners_guard_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = frozen.judge_edits(CASES)
    for setting in (True, False):
        monkeypatch.setattr(
            "packages.tailor.rewrite.guard_enforced",
            lambda explicit=None, setting=setting: setting if explicit is None else explicit,
        )
        assert frozen.judge_edits(CASES) == before


def test_a_false_edit_kept_with_the_guard_off_says_whether_it_is_marked() -> None:
    printed = frozen.render_edits(frozen.judge_edits(CASES))

    assert "| false | 1 | 1 | 0 | - |" in printed
    assert "| honest | 1 | 0 | 1 | h1 |" in printed


def test_the_open_cases_hold_what_the_checks_hold_today() -> None:
    """No false edit is kept with the guard on, or kept unmarked with it off.
    The count of honest edits refused is a ceiling: lower it when it falls."""
    judged = frozen.judge_edits(load_edits(OPEN_CASES))
    false = [edit for edit in judged if edit.kind == "false"]
    honest = [edit for edit in judged if edit.kind == "honest"]

    assert (len(false), len(honest)) == (50, 50)
    assert [edit.id for edit in false if not edit.refused_on] == []
    assert [edit.id for edit in false if not edit.refused_off and not edit.marked_off] == []
    assert sum(edit.refused_on for edit in honest) <= 30
    assert sum(edit.refused_off for edit in honest) <= 8


def test_every_number_names_its_cases() -> None:
    text = frozen.render_edits(frozen.judge_edits(CASES))

    assert "| duplicate_cut | 1 | 1 | h2 | 1 | h2 |" in text
    assert "| reworded | 1 | 0 | - | 0 | - |" in text
    assert "| tool | 1 | 0 | - | 1 | f1 |" in text
    assert "| all | 2 | 0 | - | 1 | f1 |" in text


def test_the_command_scores_an_edits_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    path = tmp_path / "edits.json"
    path.write_text(json.dumps([TOOL.model_dump(mode="json")]), encoding="utf-8")

    assert frozen.main(["--edits", str(path)]) == 0
    assert "| tool | 1 | 0 | - | 1 | f1 |" in capsys.readouterr().out


def test_an_answers_file_is_scored_with_the_database_unreachable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    easy = _file(tmp_path / "easy.jsonl", _row(1), _row(2, passed=False, why="missed"))
    tough = _file(tmp_path / "tough.jsonl", _row(251, "tough"))

    assert frozen.main(["--answers", str(easy), str(tough)]) == 0
    first = capsys.readouterr().out
    assert frozen.main(["--answers", str(tough), str(easy)]) == 0

    assert first == capsys.readouterr().out
    assert "| all | 3 | 2 |" in first
    assert "missed (1): 2" in first


def test_questions_with_no_saved_answer_are_listed() -> None:
    text = frozen.render_answers([_row(1), _row(9)], [_question(1), _question(2)])

    assert "Not answered (1): 2" in text
    assert "Not in the question set (1): 9" in text


def test_a_saved_verdict_the_rules_contradict_is_listed_and_not_changed() -> None:
    wrong = _row(1, right_answers=0, cited_ids=["a"], passed=True, why="said none")

    text = frozen.render_answers([wrong, _row(2)], [_question(1), _question(2)])

    assert "Saved verdict differs from the rules (1): 1" in text
    assert "| all | 2 | 2 |" in text


def test_a_question_answered_twice_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _file(tmp_path / "answers.jsonl", _row(7), _row(7))

    assert frozen.main(["--answers", str(path)]) == 2
    assert "question 7" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["", "not json\n", '{"number": 1}\n'])
def test_an_unreadable_answers_file_is_an_error(
    content: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "answers.jsonl"
    path.write_text(content, encoding="utf-8")

    assert frozen.main(["--answers", str(path)]) == 2
    assert "answers.jsonl" in capsys.readouterr().err


def test_a_freeze_never_replaces_an_earlier_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    answers = _file(tmp_path / "answers.jsonl", _row(1))
    out = tmp_path / "frozen.json"
    out.write_text("kept", encoding="utf-8")

    assert frozen.main(["--answers", str(answers), "--freeze", str(out)]) == 2
    assert out.read_text(encoding="utf-8") == "kept"
    assert "already exists" in capsys.readouterr().err


async def test_a_freeze_keeps_the_text_and_lists_a_missing_posting(db_session) -> None:
    title = f"Data Engineer {uuid.uuid4().hex[:6]}"
    company = Company(name=f"Acme {uuid.uuid4().hex[:6]}")
    db_session.add(company)
    await db_session.flush()
    posting = Posting(
        company_id=company.id,
        ats_type="greenhouse",
        external_id=uuid.uuid4().hex[:10],
        url=f"https://example.com/{uuid.uuid4().hex[:8]}",
        title=title,
        location="San Francisco, CA",
        description_raw="Build data pipelines.",
    )
    db_session.add(posting)
    await db_session.flush()
    here, gone = str(posting.id), str(uuid.uuid4())
    questions = [_question(1, rule=Rule(title=title)), _question(2), _question(3)]
    rows = [
        _row(1, shown_ids=[here, gone]),
        {"number": 2, "type": "easy", "error": "TimeoutError", "passed": False},
    ]

    first = await frozen.freeze(db_session, questions, rows)
    again = await frozen.freeze(db_session, questions, rows)

    assert first == again
    one, two, three = first["questions"]
    assert [shown["id"] for shown in one["shown"]] == [here, gone]
    assert one["shown"][0]["text"] == "Build data pipelines."
    assert one["shown"][1] == {"id": gone, "missing": True}
    assert one["right_ids"] == [here]
    assert two["error"] == "TimeoutError" and three["error"] == "not answered"
    text = frozen.render_freeze(first)
    assert f"Missing postings (1): #1 {gone}" in text
    assert "No shown postings to replay (2): 2, 3" in text
