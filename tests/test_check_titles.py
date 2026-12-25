import gzip
import json
from contextlib import asynccontextmanager

import pytest

from scripts import check_titles, export_pending_chunks
from tests.test_chunk_vectors_import import _posting


@pytest.fixture
def cli(db_session, monkeypatch, tmp_path):
    @asynccontextmanager
    async def session():
        yield db_session

    async def rollback():
        pass

    monkeypatch.setattr(db_session, "rollback", rollback)
    monkeypatch.setattr(check_titles.core_db, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(check_titles, "TITLE_CHECKS", tmp_path / "title_checks")
    return tmp_path / "batch"


async def add_posting(session, title, body, location="Oakland, CA", *, chunked=True):
    posting = await _posting(session, body, chunked=chunked)
    posting.title = title
    posting.location = location
    await session.flush()
    return posting


async def test_review_then_export_respects_both_verdicts(db_session, cli, capsys):
    keep = await add_posting(
        db_session, "Agentic Commerce Strategist", "Intro\nWhat you’ll do:\nBuild a checkout."
    )
    await add_posting(db_session, "Principal Engineer - Steam Turbine", "Inspect the seals.")
    listed = await add_posting(db_session, "Data Analyst", "Measure store traffic.")
    await add_posting(db_session, "Agentic Invoice Designer", "Sketch invoices.", "Austin, TX")
    await add_posting(db_session, "Agentic Library Planner", "Sort books.", chunked=False)

    args = ["--it", "--out", str(cli), "--calibrate", "0"]
    with pytest.raises(SystemExit) as error:
        await export_pending_chunks.main(args)
    assert error.value.code == 1
    assert "2 postings" in capsys.readouterr().out
    assert not cli.exists()

    await check_titles.main([])
    (review,) = check_titles.TITLE_CHECKS.glob("*.json")
    rows = json.loads(review.read_text())
    assert len(rows) == 2
    kept_row = next(row for row in rows if row["title"] == keep.title)
    assert kept_row["extract"] == "Build a checkout."
    for row in rows:
        assert row["for_us"] is None
        assert row["why"] == ""
        row["for_us"] = row["title"] == keep.title
        row["why"] = "Checked the duties."
    review.write_text(json.dumps(rows))
    await check_titles.main(["--decide", str(review)])

    await export_pending_chunks.main(args)
    (batch,) = cli.glob("*.json.gz")
    with gzip.open(batch, "rt") as handle:
        exported = json.load(handle)
    assert {row["id"] for row in exported["postings"]} == {str(keep.id), str(listed.id)}


@pytest.mark.parametrize(("verdict", "why"), [("true", "Reason"), (True, "  "), (None, "Reason")])
async def test_bad_filled_files_leave_decisions_unchanged(tmp_path, monkeypatch, verdict, why):
    monkeypatch.setattr(check_titles, "TITLE_CHECKS", tmp_path)
    decisions = tmp_path / "decisions.json"
    original = json.dumps({"a" * 64: {"for_us": False, "why": "Previously checked."}})
    decisions.write_text(original)
    filled = tmp_path / "filled.json"
    filled.write_text(json.dumps([{"key": "b" * 64, "for_us": verdict, "why": why}]))
    with pytest.raises(SystemExit) as error:
        await check_titles.main(["--decide", str(filled)])
    assert error.value.code == 1
    assert decisions.read_text() == original


async def test_export_cli_checks_verdicts_before_writing(tmp_path, monkeypatch, capsys):
    from packages.matching.chunk_vectors import Exported, PendingReport
    from packages.matching.title_watch import key

    @asynccontextmanager
    async def session():
        yield db

    class ReadSession:
        async def rollback(self):
            pass

    async def pending(session, *, scope, calibrate, title_filter):
        exported = []
        review = []
        for posting_id, title, body in candidates:
            choice = title_filter(title, body)
            if choice is None:
                review.append((title, body))
            elif choice:
                exported.append(Exported(posting_id, (body,)))
        return tuple(exported), PendingReport(
            postings=len(exported), chunks=len(exported), needs_review=tuple(review)
        )

    db = ReadSession()
    candidates = [
        ("keep", "Agentic Store Planner", "Integrate checkout."),
        ("drop", "Principal Engineer - Steam Turbine", "Inspect seals."),
    ]
    monkeypatch.setattr(export_pending_chunks.core_db, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(export_pending_chunks, "pending", pending)
    monkeypatch.setattr(check_titles, "TITLE_CHECKS", tmp_path)
    out = tmp_path / "batch"
    args = ["--it", "--out", str(out)]

    with pytest.raises(SystemExit, match="1"):
        await export_pending_chunks.main(args)
    assert "2 postings" in capsys.readouterr().out
    assert not out.exists()

    filled = tmp_path / "filled.json"
    filled.write_text(
        json.dumps(
            [
                {"key": key(title, body), "for_us": posting_id == "keep", "why": "Read duties."}
                for posting_id, title, body in candidates
            ]
        )
    )
    await check_titles.main(["--decide", str(filled)])
    await export_pending_chunks.main(args)
    (batch,) = out.glob("*.json.gz")
    with gzip.open(batch, "rt") as handle:
        exported = json.load(handle)
    assert [row["id"] for row in exported["postings"]] == ["keep"]


@pytest.mark.parametrize(
    "description",
    [
        "Sample Co began in a garage.\nWhat You'll Be Doing:\nTune the pumps.",
        "Sample Co began in a garage.\nResponsibilities:\nTune the pumps.",
        "Sample Co began in a garage.\nAbout the role\nTune the pumps.",
    ],
)
def test_the_extract_starts_at_the_work_not_the_company(description):
    assert check_titles._extract(description) == "Tune the pumps."


def test_a_posting_without_a_heading_is_shown_from_the_start():
    assert check_titles._extract("Tune the pumps.") == "Tune the pumps."
