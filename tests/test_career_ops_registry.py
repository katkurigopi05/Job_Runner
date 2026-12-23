"""career-ops' employer registry, read as a board directory and a candidate list.

The registry is somebody else's data, so every line is checked before it is
kept, and an import made from it adds companies without touching one the
owner's table already holds: a shared name may be another employer's.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import func, select

from packages.core.enums import SourceStatus
from packages.core.models import Company
from packages.crawler import jazzhr, paylocity
from packages.crawler.board_directory import BoardDirectory
from packages.crawler.career_ops_registry import (
    ATTRIBUTION_FILENAME,
    CSV_FILENAME,
    POLL_INTERVAL_S,
    parse_line,
    read_registry,
    write_directory,
)
from packages.crawler.company_csv import Classified, Row, TriageReport, read_rows, triage
from packages.crawler.registry import register_candidates
from scripts import import_career_ops

ACME = {
    "ats": "greenhouse",
    "region": "us",
    "board": "acme",
    "careers_url": "https://job-boards.greenhouse.io/acme",
    "name": "Acme",
}
ZERO_G = {
    "ats": "ashby",
    "board": "0g",
    "careers_url": "https://jobs.ashbyhq.com/0g",
    "name": "0G Labs",
    "website": "0g.ai",
}
ALLEGHENY = {
    "ats": "oraclecloud",
    "board": "allegheny-ibwwjb.fa.ocs.oraclecloud.com/CX_1",
    "careers_url": (
        "https://allegheny-ibwwjb.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs"
    ),
    "name": "Allegheny College",
}
PAYLOCITY = {
    "ats": "paylocity",
    "board": "31415926-5358-4979-8323-846264338327",
    "name": "Cedar Bakery",
    "careers_url": (
        "https://recruiting.paylocity.com/Recruiting/Jobs/All/31415926-5358-4979-8323-846264338327"
    ),
}
JAZZHR = {
    "ats": "jazzhr",
    "board": "fir-studio",
    "name": "Fir Studio",
    "careers_url": "https://fir-studio.applytojob.com/apply",
}
WIDGET_WORKDAY = {
    "ats": "workday",
    "board": "widget/wd1/External",
    "careers_url": "https://widget.wd1.myworkdayjobs.com/External",
    "name": "Widget",
}


def _line(record: object) -> str:
    return json.dumps(record)


def _checkout(tmp_path: Path, files: dict[str, list[object]]) -> Path:
    for relative, records in files.items():
        path = tmp_path / "employers" / "boards" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(_line(r) + "\n" for r in records), encoding="utf-8")
    return tmp_path


# --------------------------------------------------------------------------
# One line
# --------------------------------------------------------------------------


def test_a_board_on_a_system_we_read_is_kept_under_our_name_for_it() -> None:
    board, reason = parse_line(_line(ALLEGHENY))

    assert reason == ""
    assert board is not None
    assert board.ats == "oracle", "career-ops says oraclecloud; the crawler says oracle"
    assert board.name == "Allegheny College"


def test_a_bare_website_domain_becomes_a_url() -> None:
    """`_domain` and `domain_stem` read a URL; `0g.ai` alone reads as nothing."""
    board, _ = parse_line(_line(ZERO_G))

    assert board is not None
    assert board.website == "https://0g.ai"


def test_a_website_that_is_not_a_domain_is_dropped_not_kept() -> None:
    board, _ = parse_line(_line({**ZERO_G, "website": "see our careers page"}))

    assert board is not None
    assert board.website == ""


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (_line(WIDGET_WORKDAY), "a system the crawler does not read"),
        (_line({**ACME, "ats": "avature"}), "a system the crawler does not read"),
        (_line({**ACME, "region": "eu"}), "a region outside the search area"),
        (_line({**ACME, "name": ""}), "no usable board or name"),
        (_line({**ACME, "name": "x" * 301}), "no usable board or name"),
        (_line({**ACME, "board": 42}), "no usable board or name"),
        (_line({**ACME, "careers_url": "javascript:alert(1)"}), "no usable careers URL"),
        (_line({**ACME, "careers_url": "job-boards.greenhouse.io/acme"}), "no usable careers URL"),
        (_line({**ACME, "name": "Acme\u0007"}), "control characters"),
        ("{not json", "not JSON"),
        (_line(["greenhouse", "acme"]), "not a JSON object"),
    ],
)
def test_a_line_that_cannot_be_trusted_is_refused_with_its_reason(line: str, reason: str) -> None:
    board, why = parse_line(line)

    assert board is None
    assert why == reason


# --------------------------------------------------------------------------
# A checkout
# --------------------------------------------------------------------------


def test_reading_a_checkout_keeps_one_row_per_board_and_counts_the_rest(tmp_path: Path) -> None:
    checkout = _checkout(
        tmp_path,
        {
            "greenhouse/1.ndjson": [ACME, {**ACME, "board": "ACME", "name": "Acme Inc"}],
            "ashby/1.ndjson": [ZERO_G, {**ZERO_G, "board": "eu-co", "region": "eu"}],
            "workday/1.ndjson": [WIDGET_WORKDAY],
        },
    )

    read = read_registry(checkout)

    assert [(b.ats, b.board) for b in read.boards] == [("ashby", "0g"), ("greenhouse", "acme")]
    assert read.skipped == {
        "the same board twice": 1,
        "a region outside the search area": 1,
    }, "workday's folder is never opened, so its lines are not counted as refused"


@pytest.mark.parametrize(
    ("record", "reader", "wrong_url"),
    [
        (
            PAYLOCITY,
            paylocity.slug_for,
            PAYLOCITY["careers_url"].replace("paylocity.com", "example.org"),
        ),
        (PAYLOCITY, paylocity.slug_for, PAYLOCITY["careers_url"].replace("/All/", "/Details/")),
        (JAZZHR, jazzhr.slug_for, "https://fir-studio.example.org/apply"),
        (JAZZHR, jazzhr.slug_for, "https://fir-studio.applytojob.com/jobs"),
    ],
)
def test_import_keeps_one_readable_board_and_refuses_a_wrong_url(
    tmp_path: Path, record, reader, wrong_url: str
) -> None:
    checkout = _checkout(
        tmp_path,
        {
            f"{record['ats']}/1.ndjson": [
                record,
                record,
                {**record, "careers_url": wrong_url},
                {**record, "board": "another-board"},
            ]
        },
    )

    read = read_registry(checkout)

    assert read.by_ats() == {record["ats"]: 1}
    (board,) = read.boards
    assert reader(board.careers_url) == board.board == record["board"]
    assert read.skipped == {
        "the same board twice": 1,
        "careers URL is not a board on this system": 1,
        "board does not match careers URL": 1,
    }
    path = write_directory(read.boards, tmp_path / "out")
    assert "CC BY 4.0" in (path.parent / ATTRIBUTION_FILENAME).read_text(encoding="utf-8")
    rows, _ = read_rows(path)
    (entry,) = triage(rows).promotable
    assert (entry.ats, entry.slug) == (board.ats, board.board)


@pytest.mark.parametrize(
    ("record", "extractor"),
    [(PAYLOCITY, paylocity.PaylocityExtractor), (JAZZHR, jazzhr.JazzHRExtractor)],
)
def test_directory_resolves_new_system_by_name(tmp_path: Path, record, extractor) -> None:
    path = tmp_path / "directory.csv"
    path.write_text(
        f"ats,board,name\n{record['ats']},{record['board']},{record['name']}\n",
        encoding="utf-8",
    )
    directory = BoardDirectory.from_files([path])

    (candidate,) = directory.candidates(record["name"], website=None)

    assert (candidate.vendor, candidate.slug) == (record["ats"], record["board"])
    assert extractor().board_url(candidate.slug) == record["careers_url"]


def test_workday_conversion_checks_every_component_of_the_source_key() -> None:
    from packages.crawler import career_ops_registry

    convert = career_ops_registry.workday_site
    board = WIDGET_WORKDAY["board"]
    url = "https://widget.wd1.myworkdayjobs.com/en-US/External"
    assert convert(board, url) == ("widget.wd1.myworkdayjobs.com", "widget", "External")
    assert convert("other/wd1/External", url) is None
    assert convert("widget/wd5/External", url) is None
    assert convert("widget/wd1/external", url) is None
    assert convert(board, url.replace("myworkdayjobs.com", "example.org")) is None


def test_a_path_that_is_not_a_career_ops_checkout_says_so(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no employers/boards directory"):
        read_registry(tmp_path)


# --------------------------------------------------------------------------
# The one file both readers take
# --------------------------------------------------------------------------


@pytest.fixture
def written(tmp_path: Path) -> Path:
    checkout = _checkout(
        tmp_path / "career-ops",
        {
            "greenhouse/1.ndjson": [ACME],
            "ashby/1.ndjson": [ZERO_G],
            "oraclecloud/1.ndjson": [ALLEGHENY],
        },
    )
    return write_directory(read_registry(checkout).boards, tmp_path / "board_directories")


def test_discovery_reads_the_file_as_a_board_directory(written: Path) -> None:
    directory = BoardDirectory.from_files([written])

    assert len(directory) == 2, "Oracle is not a platform discovery proposes from"
    (candidate,) = directory.candidates("Acme", "https://acme.com")
    assert (candidate.vendor, candidate.slug) == ("greenhouse", "acme")


def test_the_import_reads_every_row_as_a_board_it_can_crawl(written: Path) -> None:
    rows, _ = read_rows(written)
    report = triage(rows)

    assert {(e.row.name, e.ats) for e in report.promotable} == {
        ("Acme", "greenhouse"),
        ("0G Labs", "ashby"),
        ("Allegheny College", "oracle"),
    }
    zero_g = next(e for e in report.promotable if e.ats == "ashby")
    assert zero_g.row.url == "https://jobs.ashbyhq.com/0g", "the board is the lead, not the site"
    assert zero_g.row.website == "https://0g.ai"


def test_the_attribution_travels_with_the_copy(written: Path) -> None:
    """CC BY 4.0: the copy is not ours to keep without saying whose it is."""
    attribution = (written.parent / ATTRIBUTION_FILENAME).read_text(encoding="utf-8")

    assert written.name == CSV_FILENAME
    assert "CC BY 4.0" in attribution
    assert "career-ops-hq/career-ops" in attribution


async def test_the_command_reports_without_touching_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _checkout(tmp_path / "career-ops", {"greenhouse/1.ndjson": [ACME]})

    code = await import_career_ops.run([str(checkout), "--out", str(tmp_path / "out")])

    assert code == 0
    assert (tmp_path / "out" / CSV_FILENAME).is_file()
    assert "report only" in capsys.readouterr().out


async def test_the_command_refuses_a_path_that_is_not_a_checkout(tmp_path: Path) -> None:
    assert await import_career_ops.run([str(tmp_path), "--out", str(tmp_path / "out")]) == 1
    assert not (tmp_path / "out").exists()


# --------------------------------------------------------------------------
# Adding companies: a held name or a held board is never touched
# --------------------------------------------------------------------------


def _board(name: str, *, ats: str = "greenhouse", slug: str = "acme") -> Classified:
    url = f"https://job-boards.greenhouse.io/{slug}"
    return Classified(
        row=Row(url=url, name=name, source_row=1), ats=ats, slug=slug, reason="a board"
    )


async def test_create_only_leaves_the_owners_row_of_the_same_name_alone(db_session) -> None:
    """The owner's sheet said Acme is acme.example; career-ops' Acme may be another Acme."""
    owners = Company(
        name="Acme",
        source_status=SourceStatus.HINT.value,
        supplied_website="https://acme.example",
        source_file="owner-sheet.csv",
        source_row=7,
    )
    db_session.add(owners)
    await db_session.flush()

    outcome = await register_candidates(
        db_session,
        TriageReport(promotable=[_board("Acme"), _board("Beta", slug="beta")]),
        source_file="career-ops-registry.csv",
        create_only=True,
    )

    assert (outcome.created, outcome.updated, outcome.held) == (1, 0, 1)
    await db_session.refresh(owners)
    assert owners.source_status == SourceStatus.HINT.value
    assert (owners.ats_type, owners.slug) == (None, None)
    assert (owners.source_file, owners.source_row) == ("owner-sheet.csv", 7)
    beta = await db_session.scalar(select(Company).where(Company.name == "Beta"))
    assert beta is not None
    assert (beta.source_status, beta.ats_type, beta.slug) == (
        SourceStatus.UNVERIFIED.value,
        "greenhouse",
        "beta",
    )


async def test_new_system_import_preserves_held_name_and_adds_unverified(
    tmp_path: Path, db_session
) -> None:
    checkout = _checkout(tmp_path, {"paylocity/1.ndjson": [PAYLOCITY], "jazzhr/1.ndjson": [JAZZHR]})
    path = write_directory(read_registry(checkout).boards, tmp_path / "out")
    rows, _ = read_rows(path)
    candidates = triage(rows).promotable
    assert {entry.ats for entry in candidates} == {"jazzhr", "paylocity"}
    owner = Company(
        name=PAYLOCITY["name"],
        source_status=SourceStatus.HINT.value,
        supplied_website="https://cedar.example",
        source_file="owner-sheet.csv",
    )
    db_session.add(owner)
    await db_session.flush()

    await import_career_ops.register_new(db_session, candidates, source_file=str(path))

    await db_session.refresh(owner)
    assert (owner.source_status, owner.ats_type, owner.slug, owner.source_file) == (
        SourceStatus.HINT.value,
        None,
        None,
        "owner-sheet.csv",
    )
    fresh = await db_session.scalar(select(Company).where(Company.name == JAZZHR["name"]))
    assert fresh is not None
    assert (fresh.source_status, fresh.ats_type, fresh.slug) == (
        SourceStatus.UNVERIFIED.value,
        "jazzhr",
        JAZZHR["board"],
    )


async def test_two_boards_under_one_name_keep_the_first(db_session) -> None:
    outcome = await register_candidates(
        db_session,
        TriageReport(promotable=[_board("Acme"), _board("Acme", ats="lever", slug="acme-lever")]),
        source_file="career-ops-registry.csv",
        create_only=True,
    )

    assert (outcome.created, outcome.held) == (1, 1)
    acme = await db_session.scalar(select(Company).where(Company.name == "Acme"))
    assert acme is not None
    assert (acme.ats_type, acme.slug) == ("greenhouse", "acme")


async def test_a_board_the_table_already_polls_is_not_added_under_another_name(
    db_session,
) -> None:
    """`Stripe, Inc.` on greenhouse/stripe is the board our `Stripe` already polls."""
    db_session.add(
        Company(
            name="Stripe",
            ats_type="greenhouse",
            slug="Stripe",
            source_status=SourceStatus.VERIFIED.value,
        )
    )
    await db_session.flush()

    message = await import_career_ops.register_new(
        db_session,
        [_board("Stripe, Inc.", slug="stripe"), _board("Beta", slug="beta")],
        source_file="career-ops-registry.csv",
    )

    assert message.startswith("1 boards already in the table")
    names = set((await db_session.scalars(select(Company.name))).all())
    assert names == {"Stripe", "Beta"}
    assert await db_session.scalar(select(func.count()).select_from(Company)) == 2


async def test_a_board_added_from_the_registry_is_polled_every_six_hours(db_session) -> None:
    """Not the column's hour: thousands of them share one host at two seconds a board."""
    await import_career_ops.register_new(
        db_session, [_board("Beta", slug="beta")], source_file="career-ops-registry.csv"
    )

    beta = await db_session.scalar(select(Company).where(Company.name == "Beta"))
    assert beta is not None
    assert beta.poll_interval_s == POLL_INTERVAL_S == 21600
