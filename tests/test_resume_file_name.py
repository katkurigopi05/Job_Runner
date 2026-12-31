"""What a résumé file is called, wherever one is written or downloaded."""

from __future__ import annotations

import uuid
from datetime import date
from pathlib import PurePosixPath

import pytest

from packages.core.models import Company, Posting, Resume
from packages.tailor.file_name import (
    MAX_PART_CHARS,
    JobName,
    download_name,
    job_name,
    resume_file_name,
)

DAY = date(2026, 12, 30)


async def _job(session, **changes) -> Posting:  # noqa: ANN001, ANN003
    mark = uuid.uuid4().hex[:8]
    company = Company(name="Zephyr Robotics", domain=f"{mark}.test")
    session.add(company)
    await session.flush()
    posting = Posting(
        company_id=company.id,
        url=f"https://boards.greenhouse.io/zephyr/jobs/{mark}",
        ats_type="greenhouse",
        external_id=mark,
        **{"title": "Data Engineer, Platform", "description_raw": "Python.", **changes},
    )
    session.add(posting)
    await session.flush()
    return posting


def test_the_name_says_whose_which_company_which_job_and_when() -> None:
    job = JobName(company="Zephyr Robotics", position="Sr. Data Engineer (Remote)")
    assert (
        resume_file_name("Ada Lovelace", job, DAY)
        == "Ada-Lovelace_Zephyr-Robotics_Sr-Data-Engineer-Remote_2026-12-30.pdf"
    )


def test_a_resume_for_no_job_says_resume() -> None:
    assert resume_file_name("Ada Lovelace", None, DAY) == "Ada-Lovelace_Resume_2026-12-30.pdf"
    assert resume_file_name(None, JobName(), DAY, suffix=".docx") == "Resume_2026-12-30.docx"


@pytest.mark.parametrize("text", ["../../etc/passwd", 'a"b\r\nX: y', "a/b\\c:d", "José  Ñandú"])
def test_no_part_can_leave_the_folder_or_break_a_header(text: str) -> None:
    name = resume_file_name(text, JobName(company=text, position=text), DAY)
    assert PurePosixPath(name).name == name
    assert name.isascii()
    assert not set(name) & set('/\\:"\r\n ')


def test_accents_become_plain_letters() -> None:
    assert resume_file_name("José Ñandú", None, DAY).startswith("Jose-Nandu_")


def test_a_long_title_is_cut_at_a_word() -> None:
    title = "Principal Engineer " * 20
    part = resume_file_name("Ada", JobName(company="Z", position=title), DAY).split("_")[2]
    assert len(part) <= MAX_PART_CHARS
    assert part.split("-")[-1] in {"Principal", "Engineer"}


async def test_the_stored_job_gives_its_company_and_title(db_session) -> None:
    posting = await _job(db_session)
    found = await job_name(db_session, posting.id)
    assert found == JobName(company="Zephyr Robotics", position="Data Engineer, Platform")
    assert await job_name(db_session, None) is None
    assert await job_name(db_session, uuid.uuid4()) is None


async def test_an_old_file_is_downloaded_under_a_name_that_says_something(
    db_session, application
) -> None:
    posting = await _job(db_session)
    resume = Resume(
        candidate_id=application.candidate_id,
        version=77,
        storage_ref="resumes/x/v77/tailored.pdf",
        parsed_json={"contact": {"name": "Ada Lovelace"}},
        tailored_for_posting_id=posting.id,
    )
    db_session.add(resume)
    await db_session.flush()
    await db_session.refresh(resume)
    day = resume.created_at.astimezone().date().isoformat()
    assert (
        await download_name(db_session, resume, ".docx")
        == f"Ada-Lovelace_Zephyr-Robotics_Data-Engineer-Platform_{day}.docx"
    )


async def test_the_owners_own_file_name_is_kept(db_session, application) -> None:
    resume = Resume(
        candidate_id=application.candidate_id, version=78, storage_ref="resumes/x/v78/My CV.pdf"
    )
    assert await download_name(db_session, resume, ".pdf") == "My CV.pdf"
