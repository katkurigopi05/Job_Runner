"""The downloads that hand out a PDF built by LaTeX. Nothing they make is stored."""

from __future__ import annotations

import io
import uuid

import pytest
from pypdf import PdfReader

from packages.core.models import Application, Posting, Resume
from packages.core.storage import get_storage
from packages.tailor import latex_build
from packages.tailor.latex_build import find_engine
from packages.tailor.parse import ParsedResume
from packages.tailor.publish import render_resume, studio_options

needs_latex = pytest.mark.skipif(find_engine() is None, reason="LaTeX is not installed")

PARSED = {
    "contact": {"name": "Jane Doe", "email": "jane@example.com", "phone": "(555) 010-0199"},
    "sections": {
        "experience": [
            "Platform Engineer, Northwind Freight  Jan 2023 - May 2025",
            "- Cut report time by 40% with a Python pipeline.",
        ],
        "skills": ["Python, Docker, Git"],
    },
}
LETTER = "Dear Northwind team,\n\nI cut report time by 40%.\n\nSincerely,\nJane Doe"


async def _stored(sessions, candidate_id: str, printed: dict, saved: dict = PARSED) -> uuid.UUID:
    """A résumé whose file prints `printed` and whose record says `saved`."""
    pdf = render_resume(ParsedResume.model_validate(printed), [], studio_options([])).pdf
    ref = f"resumes/{candidate_id}/{uuid.uuid4()}.pdf"
    get_storage().put(ref, pdf)
    async with sessions() as session:
        resume = Resume(
            candidate_id=uuid.UUID(candidate_id), version=900, storage_ref=ref, parsed_json=saved
        )
        session.add(resume)
        await session.commit()
        return resume.id


@needs_latex
@pytest.mark.parametrize("look", ["blue", "plain"])
async def test_a_resume_downloads_as_a_latex_pdf(
    client, complete_candidate, committing_sessionmaker, look: str
) -> None:
    resume = await _stored(committing_sessionmaker, complete_candidate["candidate_id"], PARSED)

    answer = await client.get(f"/resumes/{resume}/latex-pdf", params={"look": look})

    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == "application/pdf"
    assert answer.headers["x-latex-pages"] == "1"
    assert f"latex_{look}.pdf" in answer.headers["content-disposition"]
    text = PdfReader(io.BytesIO(answer.content)).pages[0].extract_text()
    assert "Cut report time by 40%" in text and "jane@example.com" in text


async def test_a_file_that_prints_more_than_its_record_is_refused(
    client, complete_candidate, committing_sessionmaker
) -> None:
    more = {**PARSED, "sections": {**PARSED["sections"], "projects": ["Depot Kit", "- Built it."]}}
    resume = await _stored(committing_sessionmaker, complete_candidate["candidate_id"], more)

    for kind in ("latex", "latex-pdf"):
        answer = await client.get(f"/resumes/{resume}/{kind}")
        assert answer.status_code == 400 and "leave something out" in answer.text


async def test_without_latex_the_answer_says_what_to_install(
    client, complete_candidate, committing_sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(latex_build, "find_engine", lambda: None)
    resume = await _stored(committing_sessionmaker, complete_candidate["candidate_id"], PARSED)

    answer = await client.get(f"/resumes/{resume}/latex-pdf")

    assert answer.status_code == 400 and "TinyTeX" in answer.json()["error"]["message"]


async def test_an_unknown_resume_or_look_is_refused(client) -> None:
    missing = uuid.uuid4()
    assert (await client.get(f"/resumes/{missing}/latex-pdf")).status_code == 404
    assert (await client.get(f"/resumes/{missing}/latex-pdf?look=pink")).is_client_error
    assert (await client.get(f"/applications/{missing}/cover-letter/latex-pdf")).status_code == 404


async def _application(sessions, owner: dict[str, str], letter: dict | None) -> uuid.UUID:
    async with sessions() as session:
        posting = Posting(url=f"https://example.com/{uuid.uuid4().hex}", description_raw="Engineer")
        session.add(posting)
        await session.flush()
        application = Application(
            candidate_id=uuid.UUID(owner["candidate_id"]),
            profile_id=uuid.UUID(owner["profile_id"]),
            url="https://example.com/apply",
            posting_id=posting.id,
            review_json={"cover_letter": letter} if letter else {},
        )
        session.add(application)
        await session.commit()
        return application.id


@needs_latex
async def test_an_accepted_letter_downloads_as_a_latex_pdf(
    client, complete_candidate, committing_sessionmaker
) -> None:
    letter = {"accepted": True, "text": LETTER}
    made = await _application(committing_sessionmaker, complete_candidate, letter)

    answer = await client.get(f"/applications/{made}/cover-letter/latex-pdf")

    assert answer.status_code == 200, answer.text
    assert answer.headers["x-latex-pages"] == "1"
    assert "Dear Northwind team," in PdfReader(io.BytesIO(answer.content)).pages[0].extract_text()


@pytest.mark.parametrize("letter", [None, {"accepted": False, "text": "An invented claim."}])
async def test_a_refused_or_missing_letter_is_not_made(
    client, complete_candidate, committing_sessionmaker, letter: dict | None
) -> None:
    made = await _application(committing_sessionmaker, complete_candidate, letter)
    assert (await client.get(f"/applications/{made}/cover-letter/latex-pdf")).status_code == 404
