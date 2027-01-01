"""The owner's choice of PDF style, and the file it ends in."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

import pytest
from pypdf import PdfReader

from packages.core.enums import PdfStyle
from packages.tailor import cache, guard_switch, pdf_finish, pdf_style
from packages.tailor.latex_build import Built, LatexFailed, LatexMissing
from packages.tailor.parse import Contact, ParsedResume
from packages.tailor.pdf_finish import letter_in_style, render_finished
from packages.tailor.publish import house_options, reshapes_untouched
from tests.latex_ready import needs_latex

LOOKS = [style for style in PdfStyle if style.look]
RESUME = ParsedResume(
    contact=Contact(name="Jane Doe", email="jane@example.com", phone="(555) 010-0199"),
    sections={
        "experience": [
            "Platform Engineer, Northwind Freight  Jan 2023 - May 2025",
            "- Cut report time by 40% with a Python pipeline.",
        ],
        "skills": ["Python, Docker, Git"],
    },
)


@pytest.fixture(autouse=True)
def choice(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The page decides, as it does in the app: nothing is set where the process started."""
    path = tmp_path / pdf_style.CHOICE_FILE
    monkeypatch.delenv(pdf_style.SETTING, raising=False)
    monkeypatch.setattr(pdf_style, "choice_path", lambda: path)
    return path


def words(pdf: bytes) -> str:
    return " ".join(PdfReader(io.BytesIO(pdf)).pages[0].extract_text().split())


def test_nothing_changes_until_a_style_is_picked() -> None:
    made = render_finished(RESUME, None, house_options())
    assert made.style is PdfStyle.STANDARD and made.fell_back is None
    assert made.stamps() == {pdf_style.STYLE_STAMP: "standard"}


@needs_latex
@pytest.mark.parametrize("style", LOOKS)
def test_the_picked_style_is_the_file_that_is_stored(style: PdfStyle) -> None:
    pdf_style.save(style)
    made = render_finished(RESUME, None, house_options())
    assert (made.style, made.pages, made.fell_back) == (style, 1, None)
    said = words(made.pdf)
    assert "Cut report time by 40%" in said and "jane@example.com" in said
    assert "LaTeX" in str(PdfReader(io.BytesIO(made.pdf)).metadata)


@pytest.mark.parametrize("problem", [LatexMissing("not installed"), LatexFailed("left out 1")])
def test_a_look_that_cannot_be_made_leaves_the_standard_file_and_says_so(
    monkeypatch: pytest.MonkeyPatch, problem: Exception
) -> None:
    def fails(*_: object) -> Built:
        raise problem

    monkeypatch.setattr(pdf_finish, "build_resume", fails)
    pdf_style.save(PdfStyle.BLUE)
    made = render_finished(RESUME, None, house_options())
    assert made.style is PdfStyle.STANDARD and "Cut report time" in words(made.pdf)
    assert made.fell_back is not None and str(problem) in made.fell_back
    assert made.stamps()[pdf_style.FELL_BACK_STAMP] == made.fell_back


def test_a_look_that_runs_longer_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_finish, "build_resume", lambda *_: Built(b"%PDF", 2))
    pdf_style.save(PdfStyle.CV_BLUE)
    made = render_finished(RESUME, None, house_options())
    assert made.style is PdfStyle.STANDARD and "2 pages" in (made.fell_back or "")


@needs_latex
def test_a_letter_follows_the_choice() -> None:
    text = "Dear team,\n\nI cut report time by 40%.\n\nJane Doe"
    assert letter_in_style(text, RESUME.contact) is None
    pdf_style.save(PdfStyle.CV_PLAIN)
    made = letter_in_style(text, RESUME.contact)
    assert made is not None and "Jane Doe (555) 010-0199" in words(made).replace(" · ", " ")
    assert letter_in_style(text, None) is None


def _key() -> str | None:
    return cache.tailoring_key(
        source_resume_id=uuid.UUID(int=1),
        content_hash="a job",
        projects=None,
        provider="stub",
        model=None,
    )


def test_a_resume_made_in_one_style_is_not_reused_for_another() -> None:
    standard = _key()
    pdf_style.save(PdfStyle.BLUE)
    blue = _key()
    pdf_style.save(PdfStyle.PLAIN)
    assert len({standard, blue, _key()}) == 3
    pdf_style.save(PdfStyle.STANDARD)
    assert _key() == standard


async def test_one_style_holds_for_a_whole_tailoring() -> None:
    pdf_style.save(PdfStyle.BLUE)

    @guard_switch.keeps_guard
    async def tailoring() -> PdfStyle:
        pdf_style.save(PdfStyle.PLAIN)
        return pdf_style.chosen()

    assert await tailoring() is PdfStyle.BLUE
    assert pdf_style.chosen() is PdfStyle.PLAIN


def test_a_resume_no_rewrite_touched_is_still_made_in_the_look() -> None:
    assert reshapes_untouched() is False
    pdf_style.save(PdfStyle.BLUE)
    assert reshapes_untouched() is True


@pytest.mark.parametrize("saved", ["{", "[]", '{"style": "pink"}', "{}"])
def test_a_choice_that_cannot_be_read_is_the_standard_style(choice: Path, saved: str) -> None:
    choice.write_text(saved)
    assert pdf_style.chosen() is PdfStyle.STANDARD


async def test_the_page_picks_a_style(client, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.api.routers import tailoring

    monkeypatch.setattr(tailoring, "find_engine", lambda: "lualatex")
    url = "/tailoring/pdf-style"
    assert (await client.get(url)).json() == {
        "style": "standard",
        "fixed": False,
        "latex_ready": True,
    }
    assert (await client.put(url, json={"style": "cv-blue"})).json()["style"] == "cv-blue"
    assert pdf_style.chosen() is PdfStyle.CV_BLUE
    for body in ({"style": "pink"}, {}, {"style": "blue", "more": 1}):
        assert (await client.put(url, json=body)).is_client_error

    monkeypatch.setattr(tailoring, "find_engine", lambda: None)
    refused = await client.put(url, json={"style": "blue"})
    assert refused.status_code == 409 and "make latex" in refused.text
    assert (await client.put(url, json={"style": "standard"})).status_code == 200


async def test_a_style_set_at_the_start_cannot_be_changed_on_the_page(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(pdf_style.SETTING, "standard")
    assert (await client.get("/tailoring/pdf-style")).json()["fixed"] is True
    assert (await client.put("/tailoring/pdf-style", json={"style": "standard"})).is_client_error


@needs_latex
async def test_a_tailored_resume_and_an_edit_of_it_are_stored_in_the_look(
    client, complete_candidate, committing_sessionmaker
) -> None:
    from packages.core.storage import get_storage
    from packages.tailor.publish import publish_tailored
    from packages.tailor.rewrite import TailorResult

    pdf_style.save(PdfStyle.CV_BLUE)
    async with committing_sessionmaker() as session:
        made = await publish_tailored(
            session,
            candidate_id=uuid.UUID(complete_candidate["candidate_id"]),
            parsed=RESUME,
            result=TailorResult(bullets=[]),
        )
        assert made is not None
        await session.commit()
        ref, resume_id, stamp = made.storage_ref, made.id, made.parsed_json[pdf_style.STYLE_STAMP]
    assert stamp == "cv-blue"
    stored = get_storage().get(ref)
    assert "moderncv" in str(PdfReader(io.BytesIO(stored)).metadata)
    assert "Cut report time by 40%" in words(stored)

    pdf_style.save(PdfStyle.PLAIN)
    sections = {**RESUME.sections, "skills": ["Python, Docker, Git, SQL"]}
    contact = {"name": "Jane Doe", "email": "jane@example.com"}
    edited = await client.post(
        f"/resumes/{resume_id}/edit", json={"contact": contact, "sections": sections}
    )
    assert edited.status_code == 201, edited.text
    parsed = (await client.get(f"/resumes/{edited.json()['id']}/parsed")).json()
    assert parsed["parsed"][pdf_style.STYLE_STAMP] == "plain"
    assert parsed["layout"]["pages"] == 1
    assert [f for f in parsed["layout"]["findings"] if f["code"] == "pdf_style"] == []


async def test_a_resume_that_fell_back_says_so_where_it_is_shown(
    client, complete_candidate, committing_sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from packages.core.models import Resume
    from packages.core.storage import get_storage

    def fails(*_: object) -> Built:
        raise LatexFailed("LaTeX took too long and was stopped.")

    monkeypatch.setattr(pdf_finish, "build_resume", fails)
    pdf_style.save(PdfStyle.BLUE)
    made = render_finished(RESUME, None, house_options())
    candidate = complete_candidate["candidate_id"]
    ref = f"resumes/{candidate}/{uuid.uuid4()}.pdf"
    get_storage().put(ref, made.pdf)
    async with committing_sessionmaker() as session:
        resume = Resume(
            candidate_id=uuid.UUID(candidate),
            version=901,
            storage_ref=ref,
            parsed_json=RESUME.model_dump(mode="json") | made.stamps(),
        )
        session.add(resume)
        await session.commit()
        resume_id = resume.id

    shown = (await client.get(f"/resumes/{resume_id}/parsed")).json()["layout"]["findings"]

    assert shown[0]["code"] == "pdf_style"
    assert shown[0]["detail"] == (
        "This file is in the standard style, not blue. LaTeX took too long and was stopped."
    )
