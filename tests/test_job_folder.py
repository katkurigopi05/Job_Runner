import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from packages.export.files import summary
from packages.export.job_folder import (
    ApprovedFile,
    ApprovedResume,
    HistoryEvent,
    JobFolder,
    PrivateDetails,
    render,
    write,
)
from packages.tailor.insights import InsightSource
from packages.tailor.plan_contract import DocumentPlan, Need, PlacedLine
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import Status

AT = datetime(2026, 12, 22, tzinfo=UTC)
RESUME_ID = UUID(int=1)
PRIVATE = PrivateDetails(
    name="Avery Fiction",
    email="avery@example.test",
    phone="555-010-1234",
    address="101 Fiction Lane",
    profile_links=("https://example.test/avery",),
    reply_alias="avery+reply@example.test",
    salary_answers=("123456 fictional credits",),
    work_authorization_answers=("Fictional work permit",),
    recruiter_mail=("Only the fictional recruiter wrote this",),
)
VALUES = (
    "Avery Fiction",
    "avery@example.test",
    "555-010-1234",
    "101 Fiction Lane",
    "https://example.test/avery",
    "avery+reply@example.test",
    "123456 fictional credits",
    "Fictional work permit",
    "Only the fictional recruiter wrote this",
)


def example(*, approved: bool = True) -> JobFolder:
    planted = " | ".join(VALUES)
    return JobFolder(
        title="Software Engineer",
        company="../CON/" + "x" * 300,
        url="https://jobs.example.test/1",
        posting_text=f"Build with Python. {planted}",
        read_at=AT,
        status="running",
        next_action="Review the application",
        plan=DocumentPlan(
            resume_id=RESUME_ID,
            posting_sha256="fixture",
            track=RoleTrack.SWE,
            top_needs=(
                Need(
                    term="Python",
                    required=True,
                    status=Status.COVERED,
                    sources=(InsightSource(kind="resume_entry", ref="work", excerpt=planted),),
                ),
            ),
            lead_with=(PlacedLine(line_id="1", section="work", text=planted, serves=("Python",)),),
            gaps=("Go",),
            unknowns=("Team size",),
        ),
        events=(HistoryEvent(kind="transition", at=AT, message=planted),),
        approved_resume=ApprovedResume(text=f"Python project\n{planted}") if approved else None,
        private=PRIVATE,
    )


def test_private_values_are_removed_from_every_exported_field() -> None:
    files = render(example())
    for filename, content in files.items():
        private_values = VALUES[:6] if filename == "job.md" else VALUES
        for value in private_values:
            assert value.encode() not in content, filename
    assert all(value.encode() in files["job.md"] for value in VALUES[6:])
    assert b"Build with Python." in files["job.md"]
    assert b"[redacted]" in files["decision.md"]
    assert b"[redacted]" in files["history.json"]
    assert b"[redacted]" in files["sources.json"]
    assert b"Python project" in files["resume.txt"]
    private = render(example(), include_private=True)
    for value in VALUES:
        assert value.encode() in private["job.md"]
        assert value.encode() in private["decision.md"]
        assert value.encode() in private["history.json"]


def test_generated_headings_do_not_count_as_private_values() -> None:
    folder = example().model_copy(
        update={"private": PrivateDetails(name="Summary", other_values=("Unknowns",))}
    )
    files = render(folder)
    assert files["README.md"].startswith(b"# Summary")
    assert b"## Unknowns" in files["decision.md"]


@pytest.mark.parametrize("field", ["posting_text", "next_action"])
def test_refuses_when_final_text_contains_a_known_value(tmp_path: Path, field: str) -> None:
    # Encoded four times: deeper than redaction reads, and the last check still finds it.
    folder = example().model_copy(update={field: "%25252561very@example.test"})
    destination = tmp_path / "export"
    with pytest.raises(ValueError, match="private value"):
        write(folder, destination)
    assert not destination.exists()


@pytest.mark.parametrize(
    ("detail", "saved", "line", "public"),
    [
        ("phone", "555-010-4477", "Call 555.010.4477", "Call [redacted]"),
        ("phone", "555-010-4477", "Call (555) 010-4477", "Call [redacted]"),
        ("phone", "555-010-4477", "Call +15550104477", "Call [redacted]"),
        ("name", "Jordan Example", "Regards, Jordan", "Regards, Jordan"),
        ("profile_links", ("https://github.com/jordan-ex",), "github.com/jordan-ex", "[redacted]"),
        (
            "profile_links",
            ("https://github.com/jordan-ex",),
            "linkedin.com/in/jordan-ex/",
            "[redacted]",
        ),
        (
            "profile_links",
            ("https://github.com/jordan-ex",),
            "www.github.com/jordan-ex/",
            "[redacted]",
        ),
        ("profile_links", ("https://github.com/jordan-ex",), "jordan-ex", "jordan-ex"),
        ("address", "12 Elm St, Oakridge, CA 90000", "Oakridge, CA", "Oakridge, CA"),
        ("address", "12 Elm St, Oakridge, CA 90000", "12 Elm St", "[redacted]"),
        ("salary_answers", ("120000",), "120000", "120000"),
        ("salary_answers", ("120000",), "120,000", "120,000"),
        ("salary_answers", ("120000",), "$120,000", "$120,000"),
        ("salary_answers", ("120000",), "120k", "120k"),
    ],
)
def test_redaction_variants(
    detail: str, saved: str | tuple[str, ...], line: str, public: str
) -> None:
    folder = example().model_copy(
        update={
            "private": PrivateDetails.model_validate({detail: saved}),
            "posting_text": line,
            "approved_resume": ApprovedResume(text=line),
        }
    )
    files = render(folder)
    assert files["job.md"].decode().endswith(f"\n\n{public}\n")
    prefix = line.split(maxsplit=1)[0] + " " if line.startswith(("Call ", "Regards, ")) else ""
    assert files["resume.txt"].decode() == prefix + "[redacted]"


def test_public_location_and_owner_name_are_treated_differently() -> None:
    folder = example().model_copy(
        update={
            "private": PrivateDetails(name="Jordan Example"),
            "title": "Engineer in Amman, Jordan",
            "company": "Jordanian Labs",
            "posting_text": "Work in Amman, Jordan.",
            "approved_resume": ApprovedResume(text="Project", cover_letter="Regards, Jordan"),
        }
    )
    files = render(folder)
    assert b"Engineer in Amman, Jordan at Jordanian Labs" in files["README.md"]
    assert b"Work in Amman, Jordan." in files["job.md"]
    assert files["cover-letter.txt"] == b"Regards, [redacted]"


@pytest.mark.parametrize("answer", ["No", "Yes", "5", "true", "false", "17.50"])
def test_short_answers_are_not_exported_as_answers(answer: str) -> None:
    line = "No experience required. Yes, 5 openings are available. Unknowns remain; true and false."
    folder = example().model_copy(
        update={
            "private": PrivateDetails(work_authorization_answers=(answer,), other_values=(answer,)),
            "posting_text": line,
            "approved_resume": ApprovedResume(text=line),
        }
    )
    files = render(folder)
    assert files["job.md"].decode().endswith(line + "\n")
    assert files["resume.txt"].decode() == line
    assert b"## Unknowns" in files["decision.md"]
    for include_private in (True, False):
        history = json.loads(render(folder, include_private=include_private)["history.json"])
        assert answer not in history.get("private_details", {}).get(
            "work_authorization_answers", ()
        )


def test_owner_partial_names_and_answers_match_whole_words() -> None:
    folder = example().model_copy(
        update={
            "private": PrivateDetails(name="Jordan Example", other_values=("Orion", "Unknown")),
            "approved_resume": ApprovedResume(text="Jordanian, Jordan; Orion, Orions; Unknowns."),
        }
    )
    assert render(folder)["resume.txt"] == b"Jordanian, [redacted]; [redacted], Orions; Unknowns."


def test_resume_line_containing_only_a_phone_is_redacted() -> None:
    folder = example().model_copy(
        update={
            "private": PrivateDetails(phone="555-010-4477"),
            "approved_resume": ApprovedResume(text="(555) 010-4477"),
        }
    )
    assert render(folder)["resume.txt"] == b"[redacted]"


def test_fixed_paths_and_no_overwrite(tmp_path: Path) -> None:
    folder = example()
    parent = tmp_path / "chosen"
    parent.mkdir()
    destination = parent / "export"
    files = render(folder)
    write(folder, destination)
    assert [path.name for path in parent.iterdir()] == ["export"]
    assert sorted(path.name for path in destination.iterdir()) == sorted(files)
    with pytest.raises(FileExistsError):
        write(folder, destination)


def test_deterministic_and_unapproved() -> None:
    folder = example(approved=False)
    assert render(folder) == render(folder)
    assert "resume.txt" not in render(folder)
    assert "cover-letter.txt" not in render(folder)


@pytest.mark.parametrize("filename", ["job.md", "sources.json"])
def test_reader_verifies_all_files(tmp_path: Path, filename: str) -> None:
    destination = tmp_path / "export"
    folder = example()
    write(folder, destination)
    assert summary(destination) == render(folder)["README.md"].decode()
    with (destination / filename).open("ab") as target:
        target.write(b" ")
    with pytest.raises(ValueError, match="SHA-256"):
        summary(destination)


def test_approved_attachment_has_redacted_text_and_private_original() -> None:
    folder = example().model_copy(
        update={
            "approved_resume": ApprovedResume(
                resume_id=RESUME_ID,
                text="Résumé",
                cover_letter=f"Regards, {VALUES[0]}",
                originals=(ApprovedFile(name="cover-letter.pdf", data=VALUES[0].encode()),),
            )
        }
    )
    shared = render(folder)
    assert shared["cover-letter.txt"] == b"Regards, [redacted]"
    assert "cover-letter.pdf" not in shared
    private = render(folder, include_private=True)
    assert private["cover-letter.pdf"] == VALUES[0].encode()
