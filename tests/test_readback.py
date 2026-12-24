"""Check that a job site can read the finished résumé.

Tests that `readback_findings` catches when contact details or sections
are missing from the PDF, using `render_resume` to build real PDFs from
parsed résumés.
"""

from __future__ import annotations

from apps.api.routers import resumes
from packages.tailor.assemble import AssemblyOptions, render_resume
from packages.tailor.parse import Contact, ParsedResume, parse_text
from packages.tailor.readback import readback_findings

RESUME_TEXT = """\
Jane Doe
jane@example.com | (555) 123-4567

SUMMARY
Backend engineer.

EXPERIENCE
Acme Corp Jan 2021 - Present
Built pipelines.

EDUCATION
State University Aug 2016 - May 2020
Bachelor of Science.

SKILLS
Languages  Python, SQL
"""


def _render(resume: ParsedResume) -> bytes:
    """Render a PDF from a parsed résumé."""
    rendered = render_resume(resume, options=AssemblyOptions())
    return rendered.pdf


def test_a_clean_resume_has_no_findings() -> None:
    """A normal résumé renders cleanly and has nothing to report."""
    resume = parse_text(RESUME_TEXT)
    pdf = _render(resume)
    findings = readback_findings(pdf, resume)
    assert findings == []


def test_missing_email_is_reported() -> None:
    """When the résumé has an email but the PDF does not, it is reported."""
    resume = parse_text(RESUME_TEXT)
    assert resume.contact.email == "jane@example.com"

    # Build a PDF without the email but keep the phone
    no_email_resume = ParsedResume(
        contact=Contact(name="Jane Doe", phone="(555) 123-4567"),
        sections=resume.sections,
        raw_lines=[line for line in resume.raw_lines if "jane@example.com" not in line],
    )
    pdf = _render(no_email_resume)
    findings = readback_findings(pdf, resume)

    assert len(findings) == 1
    assert findings[0].code == "contact_unread"
    assert "email" in findings[0].detail.lower()
    assert "jane@example.com" not in findings[0].detail


def test_missing_phone_is_reported() -> None:
    """When the résumé has a phone but the PDF does not, it is reported."""
    resume = parse_text(RESUME_TEXT)
    assert resume.contact.phone is not None

    no_phone_resume = ParsedResume(
        contact=Contact(name="Jane Doe", email="jane@example.com"),
        sections=resume.sections,
        raw_lines=[line for line in resume.raw_lines if "555" not in line],
    )
    pdf = _render(no_phone_resume)
    findings = readback_findings(pdf, resume)

    assert len(findings) == 1
    assert findings[0].code == "contact_unread"
    assert "phone" in findings[0].detail.lower()
    assert "(555)" not in findings[0].detail


def test_missing_section_is_reported_by_name() -> None:
    """When a section with lines is not in the PDF, it is reported by name."""
    resume = parse_text(RESUME_TEXT)
    assert "experience" in resume.sections

    # Render a PDF that has no Experience section
    no_experience_resume = ParsedResume(
        contact=resume.contact,
        sections={name: lines for name, lines in resume.sections.items() if name != "experience"},
        raw_lines=[line for line in resume.raw_lines if "Acme Corp" not in line],
    )
    pdf = _render(no_experience_resume)
    findings = readback_findings(pdf, resume)

    assert len(findings) == 1
    assert findings[0].code == "section_unread"
    assert "experience" in findings[0].detail.lower()


def test_pdf_without_text_reports_no_text_only() -> None:
    """A PDF with no extractable text gets one no_text finding and stops."""
    resume = parse_text(RESUME_TEXT)

    # Create a truly text-less PDF with raw PDF bytes
    no_text_pdf = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj
xref
0 4
0000000000 65535 f 
0000000009 00000 n 
0000000058 00000 n 
0000000115 00000 n 
trailer<</Size 4/Root 1 0 R>>
startxref
178
%%EOF"""

    findings = readback_findings(no_text_pdf, resume)
    assert len(findings) == 1
    assert findings[0].code == "no_text"
    assert findings[0].page == 1


def test_no_detail_holds_email_or_phone() -> None:
    """Every finding's detail is a plain sentence with no PII."""
    resume = parse_text(RESUME_TEXT)
    email = resume.contact.email
    phone = resume.contact.phone

    # Build a PDF missing both email and phone
    no_contact_resume = ParsedResume(
        contact=Contact(name="Jane Doe"),
        sections=resume.sections,
        raw_lines=[line for line in resume.raw_lines if email not in line and phone not in line],
    )
    pdf = _render(no_contact_resume)
    findings = readback_findings(pdf, resume)

    assert len(findings) >= 1
    for finding in findings:
        assert email not in finding.detail
        assert phone not in finding.detail


def test_the_review_screen_gets_these_beside_the_page_findings(monkeypatch) -> None:
    resume = parse_text(RESUME_TEXT)
    pdf = _render(resume)
    asked_for = resume.model_copy(
        update={"contact": Contact(name="Jane Doe", email="other@example.com")}
    )

    class Storage:
        def get(self, _ref: str) -> bytes:
            return pdf

    monkeypatch.setattr(resumes, "get_storage", Storage)

    clean = resumes._layout_of("resume.pdf", resume)
    lost = resumes._layout_of("resume.pdf", asked_for)

    assert clean is not None and lost is not None
    assert lost.pages == clean.pages
    assert [f.code for f in lost.findings] == [*(f.code for f in clean.findings), "contact_unread"]
    assert resumes._layout_of("resume.docx", asked_for) is None
